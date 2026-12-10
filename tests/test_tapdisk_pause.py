from sm_typing import override

import sys
import unittest
import uuid
from unittest import mock

import blktap2
import tapdisk_pause


class TestTapdiskPause(unittest.TestCase):
    @override
    def setUp(self):
        self.mock_session = mock.MagicMock()
        log_patcher = mock.patch("tapdisk_pause.util.SMlog")
        self.mock_log = log_patcher.start()
        exists_patcher = mock.patch('tapdisk_pause.os.path.exists')
        self.mock_exists = exists_patcher.start()
        lock_patcher = mock.patch('tapdisk_pause.Lock')
        self.mock_lock = lock_patcher.start()
        self.mock_tapdisk = mock.create_autospec(blktap2.Tapdisk)
        blktap2_patcher = mock.patch('tapdisk_pause.blktap2')
        self.mock_blktap2 = blktap2_patcher.start()
        self.mock_blktap2.Tapdisk.major.return_value = 254
        vdi_patcher = mock.patch('tapdisk_pause.VDI')
        self.mock_vdi = vdi_patcher.start()
        self.mock_blktap2.Tapdisk.from_minor.side_effect = lambda x: self.mock_tapdisk
        readlink_patcher = mock.patch('tapdisk_pause.os.readlink')
        self.mock_readlink = readlink_patcher.start()
        self.mock_readlink.side_effect = lambda x: x
        get_dev_patcher = mock.patch('tapdisk_pause._getDevMajor_minor')
        self.mock_getdev = get_dev_patcher.start()
        self.addCleanup(mock.patch.stopall)

    def test_refresh_success(self):
        # Arrange
        vdi_uuid = str(uuid.uuid4())
        sr_uuid = str(uuid.uuid4())
        args = {
            'vdi_uuid': vdi_uuid,
            'sr_uuid': sr_uuid
        }

        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False
        self.mock_tapdisk.is_paused.return_value = False

        # Act
        tapdisk_pause.tapRefresh(self.mock_session, args)

        # Assert
        self.mock_tapdisk.pause.assert_called_once_with()
        self.mock_tapdisk.unpause.assert_called_once_with(
            None, None, None, None)

    def test_refresh_recover_from_failed(self):
        """
        If a previous refresh has failed after pausing the tapdisk, recover
        """
        # Arrange
        vdi_uuid = str(uuid.uuid4())
        sr_uuid = str(uuid.uuid4())
        args = {
            'vdi_uuid': vdi_uuid,
            'sr_uuid': sr_uuid
        }

        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False
        self.mock_tapdisk.is_paused.return_value = True
        test_sm_config = {}
        xapi_session = self.mock_session.xenapi
        xapi_session.VDI.get_sm_config.return_value = test_sm_config

        # Act
        tapdisk_pause.tapRefresh(self.mock_session, args)

        # Assert
        self.mock_tapdisk.pause.assert_not_called()
        self.mock_tapdisk.unpause.assert_called_once_with(
            None, None, None, None)

    def unpause_args(self, **kwargs):
        args = {'vdi_uuid': str(uuid.uuid4()), 'sr_uuid': str(uuid.uuid4())}
        args.update(kwargs)
        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False
        return args

    def mock_xenstore(self, supported=True, notify_reads=3):
        """Back-ends 1/768 and 2/832 use the tapdisk (fe:5), 2/768 another one.

        Like tapback, publish the new size of a connected back-end, here
        once its sectors have been read notify_reads times after the
        notification (None: never).
        """
        backends = {
            'backend/vbd3': ['1', '2'],
            'backend/vbd3/1': ['768'],
            'backend/vbd3/2': ['768', '832']
        }
        # Like xen.lowlevel.xs, read() returns bytes
        keys = {
            'backend/vbd3/1/768/physical-device': b'fe:5',
            'backend/vbd3/2/768/physical-device': b'fe:6',
            'backend/vbd3/2/832/physical-device': b'fe:5',
            'backend/vbd3/1/768/feature-online-resize': b'1',
            'backend/vbd3/1/768/state': b'4',
            'backend/vbd3/1/768/sectors': b'2048',
            'backend/vbd3/2/832/state': b'4',
            'backend/vbd3/2/832/sectors': b'2048',
        }
        if supported:
            keys['backend/vbd3/2/832/feature-online-resize'] = b'1'
        notified = {}

        def read(t, path):
            backend, key = path.rsplit('/', 1)
            if key == 'sectors' and backend in notified:
                notified[backend] += 1
                if notify_reads is not None and \
                        notified[backend] > notify_reads and \
                        keys[backend + '/state'] == b'4':
                    return b'4096'
            return keys.get(path)

        def write(t, path, value):
            # the plugin only writes online-resize
            notified[path.rsplit('/', 1)[0]] = 0

        xen = mock.MagicMock()
        xs = xen.lowlevel.xs.xs.return_value
        xs.keys = keys
        xs.ls.side_effect = lambda t, path: backends.get(path)
        xs.read.side_effect = read
        xs.write.side_effect = write
        patcher = mock.patch.dict(sys.modules, {
            'xen': xen, 'xen.lowlevel': xen.lowlevel,
            'xen.lowlevel.xs': xen.lowlevel.xs})
        patcher.start()
        self.addCleanup(patcher.stop)
        return xs

    def warnings(self):
        return [c[0][0] for c in self.mock_log.call_args_list
                if c[0][0].startswith('Warning')]

    @mock.patch('tapdisk_pause.time.sleep')
    def test_unpause_resize_notifies_tapback(self, mock_sleep):
        args = self.unpause_args(resize='true')
        xs = self.mock_xenstore()

        self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        self.mock_tapdisk.unpause.assert_called_once()
        self.assertEqual(xs.write.call_args_list, [
            mock.call('', 'backend/vbd3/1/768/online-resize', '1'),
            mock.call('', 'backend/vbd3/2/832/online-resize', '1')])
        # tapback published the new size on the 4th check
        self.assertEqual(mock_sleep.call_count, 3)
        self.assertEqual(self.warnings(), [])

    @mock.patch('tapdisk_pause.time.sleep')
    def test_unpause_resize_tapback_not_notified(self, mock_sleep):
        args = self.unpause_args(resize='true')
        self.mock_xenstore(notify_reads=None)

        # The tapdisk is unpaused: the unpause must not be reported as failed
        self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        self.assertEqual(mock_sleep.call_count,
                         tapdisk_pause.RESIZE_NOTIFY_TIMEOUT * 10)
        warnings = self.warnings()
        self.assertEqual(len(warnings), 2)
        self.assertIn('backend/vbd3/1/768', warnings[0])
        self.assertIn('backend/vbd3/2/832', warnings[1])

    @mock.patch('tapdisk_pause.time.sleep')
    def test_unpause_resize_front_end_not_connected(self, mock_sleep):
        args = self.unpause_args(resize='true')
        xs = self.mock_xenstore()
        # tapback publishes the new size of 1/768 when it connects
        xs.keys['backend/vbd3/1/768/state'] = b'2'

        tapdisk_pause.tapUnpause(self.mock_session, args)

        self.assertEqual(len(xs.write.call_args_list), 2)
        self.assertEqual(mock_sleep.call_count, 3)
        self.assertEqual(self.warnings(), [])

    @mock.patch('tapdisk_pause.time.sleep')
    def test_unpause_resize_no_backend(self, mock_sleep):
        args = self.unpause_args(resize='true')
        self.mock_getdev.return_value = (254, 7)
        xs = self.mock_xenstore()

        self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        xs.write.assert_not_called()
        mock_sleep.assert_not_called()
        self.assertIn('No vbd3 back-end', str(self.mock_log.call_args_list))

    def test_unpause_resize_notify_failure_is_not_fatal(self):
        args = self.unpause_args(resize='true')
        xs = self.mock_xenstore()
        xs.ls.side_effect = RuntimeError('xenstore error')

        # The tapdisk is unpaused: the unpause must not be reported as failed
        self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        self.mock_tapdisk.unpause.assert_called_once()

    def test_unpause_without_resize_does_not_notify(self):
        args = self.unpause_args()
        xs = self.mock_xenstore()

        tapdisk_pause.tapUnpause(self.mock_session, args)

        xs.write.assert_not_called()

    def test_check_resize_supported(self):
        args = self.unpause_args()
        self.mock_tapdisk.stats.return_value = {'features': ['online-resize']}
        self.mock_xenstore()

        self.assertEqual(tapdisk_pause.tapCheckResize(self.mock_session, args), 'True')

        self.mock_tapdisk.pause.assert_not_called()

    def test_check_resize_old_tapdisk(self):
        args = self.unpause_args()
        self.mock_tapdisk.stats.return_value = {'read_caching': 'false'}
        self.mock_xenstore()

        self.assertEqual(tapdisk_pause.tapCheckResize(self.mock_session, args),
                         'its tapdisk started before the blktap upgrade, restart its VM')

    def test_check_resize_old_tapback(self):
        args = self.unpause_args()
        self.mock_tapdisk.stats.return_value = {'features': ['online-resize']}
        # The tapback of back-end 2/832 was started before the upgrade
        self.mock_xenstore(supported=False)

        self.assertEqual(tapdisk_pause.tapCheckResize(self.mock_session, args),
                         'its tapback started before the blktap upgrade, restart its VM')

    def test_check_resize_blkback(self):
        args = self.unpause_args()
        self.mock_tapdisk.stats.return_value = {'features': ['online-resize']}
        xs = self.mock_xenstore()
        # A blkback back-end uses the tapdisk too
        vbd3_ls = xs.ls.side_effect
        blkback = {'backend/vbd': ['0'], 'backend/vbd/0': ['51712']}
        xs.ls.side_effect = lambda t, path: blkback.get(path) or vbd3_ls(t, path)
        xs.keys['backend/vbd/0/51712/physical-device'] = b'fe:5'

        self.assertEqual(tapdisk_pause.tapCheckResize(self.mock_session, args),
                         "a guest uses it through blkback, which can't take a live resize")

    def test_check_resize_not_attached_here(self):
        args = self.unpause_args()
        self.mock_exists.return_value = False

        self.assertEqual(tapdisk_pause.tapCheckResize(self.mock_session, args), 'True')

        self.mock_tapdisk.stats.assert_not_called()
