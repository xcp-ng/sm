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

    def test_unpause_resize_notifies_tapback(self):
        vdi_uuid = str(uuid.uuid4())
        sr_uuid = str(uuid.uuid4())
        args = {
            'vdi_uuid': vdi_uuid,
            'sr_uuid': sr_uuid,
            'resize': 'true'
        }
        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False

        vdi_path = '/dev/sm/backend/%s/%s' % (sr_uuid, vdi_uuid)
        backends = {
            'backend/vbd3': ['1', '2'],
            'backend/vbd3/1': ['768'],
            'backend/vbd3/2': ['768', '832']
        }
        # Like xen.lowlevel.xs, read() returns bytes
        params = {
            'backend/vbd3/1/768/params': vdi_path.encode(),
            'backend/vbd3/2/768/params': b'/dev/sm/backend/other/vdi',
            'backend/vbd3/2/832/params': vdi_path.encode()
        }
        xen = mock.MagicMock()
        xs = xen.lowlevel.xs.xs.return_value
        xs.ls.side_effect = lambda t, path: backends.get(path)
        xs.read.side_effect = lambda t, path: params.get(path)

        with mock.patch.dict(sys.modules, {
                'xen': xen, 'xen.lowlevel': xen.lowlevel,
                'xen.lowlevel.xs': xen.lowlevel.xs}):
            self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        self.mock_tapdisk.unpause.assert_called_once()
        self.assertEqual(xs.write.call_args_list, [
            mock.call('', 'backend/vbd3/1/768/resize-device', '1'),
            mock.call('', 'backend/vbd3/2/832/resize-device', '1')])

    def test_unpause_resize_notify_failure_is_not_fatal(self):
        args = {
            'vdi_uuid': str(uuid.uuid4()),
            'sr_uuid': str(uuid.uuid4()),
            'resize': 'true'
        }
        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False
        xen = mock.MagicMock()
        xen.lowlevel.xs.xs.return_value.ls.side_effect = RuntimeError('xenstore error')

        with mock.patch.dict(sys.modules, {
                'xen': xen, 'xen.lowlevel': xen.lowlevel,
                'xen.lowlevel.xs': xen.lowlevel.xs}):
            # The tapdisk is unpaused: the unpause must not be reported as failed
            self.assertEqual(tapdisk_pause.tapUnpause(self.mock_session, args), 'True')

        self.mock_tapdisk.unpause.assert_called_once()

    def test_unpause_without_resize_does_not_notify(self):
        args = {
            'vdi_uuid': str(uuid.uuid4()),
            'sr_uuid': str(uuid.uuid4())
        }
        self.mock_getdev.return_value = (254, 5)
        test_vdi = self.mock_vdi.VDI.from_uuid.return_value
        test_vdi._get_blocktracking_status.return_value = False
        xen = mock.MagicMock()

        with mock.patch.dict(sys.modules, {
                'xen': xen, 'xen.lowlevel': xen.lowlevel,
                'xen.lowlevel.xs': xen.lowlevel.xs}):
            tapdisk_pause.tapUnpause(self.mock_session, args)

        xen.lowlevel.xs.xs.assert_not_called()
