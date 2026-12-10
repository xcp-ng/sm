from sm_typing import override

import unittest
import unittest.mock as mock

import VDI
import xs_errors


class TestPausedForResize(unittest.TestCase):
    @override
    def setUp(self):
        pause_patcher = mock.patch('blktap2.VDI.tap_pause', return_value=True)
        self.mock_pause = pause_patcher.start()
        unpause_patcher = mock.patch('blktap2.VDI.tap_unpause', return_value=True)
        self.mock_unpause = unpause_patcher.start()
        self.addCleanup(mock.patch.stopall)

        attached_patcher = mock.patch('VDI.util.get_hosts_attached_on',
                                      return_value=['host'])
        self.mock_attached = attached_patcher.start()

        self.vdi = VDI.VDI.__new__(VDI.VDI)
        self.vdi.session = mock.MagicMock()
        self.vdi.size = 10

    def test_not_attached(self):
        with self.vdi._paused_for_resize('sr', 'vdi', []):
            self.vdi.size = 20

        self.mock_pause.assert_not_called()
        self.mock_unpause.assert_not_called()

    def test_resized(self):
        with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
            self.mock_pause.assert_called_once_with(self.vdi.session, 'sr', 'vdi')
            self.mock_unpause.assert_not_called()
            self.vdi.size = 20

        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=True)

    def test_failure_before_resize(self):
        error = ValueError('resize failed')

        with self.assertRaises(ValueError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                raise error

        # The original error, and no resize notification
        self.assertIs(e.exception, error)
        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=False)

    def test_failure_after_resize(self):
        error = ValueError('cbt failed')

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                self.vdi.size = 20
                raise error

        self.assertEqual(e.exception.errno, 110)  # VDIResize
        self.assertIn('resized to 20 bytes, then failed: cbt failed', str(e.exception))
        self.assertIs(e.exception.__cause__, error)
        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=True)

    def test_interrupted(self):
        # Not an Exception: unpaused, then raised as is
        with self.assertRaises(KeyboardInterrupt):
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                self.vdi.size = 20
                raise KeyboardInterrupt()

        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=True)

    def test_pause_failure(self):
        self.mock_pause.return_value = False

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                self.fail('must not resize') # pragma: no cover

        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('failed to pause', str(e.exception))
        self.mock_unpause.assert_not_called()

    def test_attached_meanwhile(self):
        # Attached on another host between the check and the pause
        self.mock_attached.return_value = ['host', 'new host']

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                self.fail('must not resize') # pragma: no cover

        self.assertEqual(e.exception.errno, 110)  # VDIResize
        self.assertIn('attached on another host meanwhile', str(e.exception))
        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=False)

    def test_detached_meanwhile(self):
        self.mock_attached.return_value = []

        with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
            self.vdi.size = 20

        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=True)

    def test_keep_paused(self):
        error = VDI.keep_paused(xs_errors.XenError('VDIUnavailable', opterr='image damaged'))

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                raise error

        self.assertIs(e.exception, error)
        self.mock_unpause.assert_not_called()

    def test_unpause_failure(self):
        self.mock_unpause.return_value = False

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                pass

        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('failed to unpause', str(e.exception))
        self.assertNotIn('resized', str(e.exception))

    def test_unpause_failure_after_resize(self):
        self.mock_unpause.return_value = False

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                self.vdi.size = 20

        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('resized to 20 bytes, but still paused', str(e.exception))
        self.mock_unpause.assert_called_once_with(
            self.vdi.session, 'sr', 'vdi', resize=True)

    def test_failure_and_unpause_failure_keeps_error(self):
        self.mock_unpause.return_value = False
        error = ValueError('resize failed')

        with self.assertRaises(xs_errors.SROSError) as e:
            with self.vdi._paused_for_resize('sr', 'vdi', ['host']):
                raise error

        self.assertIn('failed to unpause', str(e.exception))
        self.assertIn('resize failed', str(e.exception))
        self.assertIs(e.exception.__cause__, error)


class TestGetHostsToPauseForResize(unittest.TestCase):
    @override
    def setUp(self):
        self.mock_check = mock.patch('blktap2.VDI.tap_check_resize', return_value={}).start()
        self.mock_attached = mock.patch('VDI.util.get_hosts_attached_on',
                                        return_value=['host']).start()
        self.mock_migration = mock.patch('VDI.util.get_vdi_migration', return_value=None).start()
        self.addCleanup(mock.patch.stopall)

        self.vdi = VDI.VDI.__new__(VDI.VDI)
        self.vdi.session = mock.MagicMock()
        self.vdi.session.xenapi.VDI.get_sm_config.return_value = {}

    def test_not_attached(self):
        self.mock_attached.return_value = []

        self.assertEqual(self.vdi._get_hosts_to_pause_for_resize('sr', 'vdi'), [])
        self.mock_migration.assert_not_called()
        self.mock_check.assert_not_called()

    def test_attached(self):
        self.assertEqual(self.vdi._get_hosts_to_pause_for_resize('sr', 'vdi'), ['host'])
        self.mock_check.assert_called_once_with(self.vdi.session, 'sr', 'vdi', ['host'])

    def test_migration(self):
        self.mock_migration.return_value = 'migrate_send'

        with self.assertRaises(xs_errors.SROSError) as e:
            self.vdi._get_hosts_to_pause_for_resize('sr', 'vdi')

        self.assertEqual(e.exception.errno, 110)  # VDIResize
        self.assertIn('migrate_send in progress', str(e.exception))
        self.mock_migration.assert_called_once_with(self.vdi.session, 'vdi')

    def test_intellicache(self):
        self.vdi.session.xenapi.VDI.get_sm_config.return_value = {
            'host_OpaqueRef:host': 'RW', 'caching': 'true', 'on_boot': 'persist'}

        with self.assertRaises(xs_errors.SROSError) as e:
            self.vdi._get_hosts_to_pause_for_resize('sr', 'vdi')

        self.assertEqual(e.exception.errno, 110)  # VDIResize
        self.assertIn('IntelliCache', str(e.exception))

    def test_unsupported_host(self):
        self.mock_check.return_value = {'host': 'its tapdisk is too old'}
        self.vdi.session.xenapi.host.get_name_label.return_value = 'host1'

        with self.assertRaises(xs_errors.SROSError) as e:
            self.vdi._get_hosts_to_pause_for_resize('sr', 'vdi')

        self.assertEqual(e.exception.errno, 110)  # VDIResize
        self.assertIn('on host1, its tapdisk is too old', str(e.exception))
