from sm_typing import List, Set, override

import base64
import errno
import json
from io import StringIO
import unittest
import unittest.mock as mock
import os
import sys
import syslog
import uuid

import blktap2
import util
import xs_errors
import XenAPI

from vditype import VdiType

class BogusException(Exception):
    pass


class TestTapdisk(unittest.TestCase):
    #
    # There is a bug in python mocking that prevents @Classmethods being mocked
    # hence no usual decorator mocks and the monkey patching.
    # https://bugs.python.org/issue23078
    #
    @override
    def setUp(self) -> None:
        subprocess_patcher = mock.patch("blktap2.subprocess")
        self.mock_subprocess = subprocess_patcher.start()

        self.real_tapctl = blktap2.TapCtl
        self.real_command_failure = blktap2.TapCtl.CommandFailure
        tapctl_patcher = mock.patch('blktap2.TapCtl', autospec=True)
        self.mock_tapctl = tapctl_patcher.start()
        self.mock_tapctl.CommandFailure = self.real_command_failure

        self.addCleanup(mock.patch.stopall)

    @mock.patch('blktap2.util.pread2', autospec=True)
    def test_cgclassify_normal_call(self, mock_pread2):
        blktap2.Tapdisk.cgclassify(123)
        mock_pread2.assert_called_with(['cgclassify', '123'])

    @mock.patch('blktap2.util.pread2', autospec=True)
    @mock.patch('blktap2.util.logException', autospec=True)
    def test_cgclassify_exception_swallow(self, mock_log, mock_pread2):
        mock_pread2.side_effect = util.CommandException(999)
        blktap2.Tapdisk.cgclassify(123)
        mock_pread2.assert_called_with(['cgclassify', '123'])
        self.assertEqual(mock_log.call_count, 1)

    @mock.patch('blktap2.Tapdisk.cgclassify')
    def test_cgclassify_called_by_launch_on_tap(self, mock_cgclassify):
        blktap = mock.MagicMock()
        blktap.minor = 2

        self.mock_tapctl.spawn.return_value = 123

        mock_cgclassify.side_effect = BogusException

        with self.assertRaises(BogusException) as cf:
            tap = blktap2.Tapdisk.launch_on_tap(blktap,
                                                "not used",
                                                "not used",
                                                "not used")

        mock_cgclassify.assert_called_with(123)

    def test_list(self):
        # For this one we want the real TapCtl
        blktap2.TapCtl = self.real_tapctl
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = \
            "pid=705 minor=0 state=0 args=vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09"
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.return_value = mock_process

        results = list(blktap2.Tapdisk.list())

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'list'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)
        self.assertEqual(1, len(results))
        self.assertEqual(705, results[0].pid)
        self.assertEqual(0, results[0].minor)
        self.assertEqual(0, results[0].state)
        self.assertEqual('/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09',
                         results[0].path)
        self.assertEqual('vhd', results[0].type)

    @mock.patch('blktap2.Tapdisk.cgclassify')
    def test_open_empty_cd(self, mock_cgclassify):
        blktap = mock.MagicMock()
        blktap.minor = 2

        def no_medium(pid, minor, type, path, options):
            info = {'status': 123}
            raise self.real_command_failure(
                'dummy command', **info)

        self.mock_tapctl.spawn.return_value = 123
        self.mock_tapctl.open.side_effect = no_medium

        with self.assertRaises(xs_errors.SROSError) as srose:
            blktap2.Tapdisk.launch_on_tap(
                blktap, "/dev/sr0", "not used", "not used")

        self.assertEqual(456, srose.exception.errno)

    @mock.patch('blktap2.os.listdir', autospec=True)
    @mock.patch('blktap2.os.readlink', autospec=True)
    @mock.patch('blktap2.os.path.exists', autospec=True)
    def test_from_minor_success(self, mock_exists, mock_readlink, mock_listdir):
        # Arrange
        proc_paths = {
            '/proc': ['14378', '20947', '21245', '21457'],
            '/proc/21245/fd': OSError(errno.ENOENT, ""),
            '/proc/21457/fd': ['4', '5']
        }
        mock_paths = {"/dev/xen/blktap-2/blktap3"}

        link_paths = {
            "/proc/14378/exe": OSError(errno.ENOENT, ""),
            "/proc/20947/exe": "/bin/bash",
            "/proc/21245/exe": "/usr/libexec/tapdisk",
            "/proc/21457/exe": "/usr/libexec/tapdisk",
            "/proc/21457/fd/4": OSError(errno.ENOENT, ""),
            "/proc/21457/fd/5": "/dev/xen/blktap-2/blktap3"}

        def exists(path):
            return path in mock_paths or path in link_paths.keys()

        def readlink(path):
            result = link_paths.get(path)

            if isinstance(result, Exception):
                raise result

            return result

        def listdir(path):
            result = proc_paths.get(path)
            print(f"Result for path {path} is {result}")
            if isinstance(result, Exception):
                raise result

            return result

        mock_listdir.side_effect = listdir
        mock_exists.side_effect = exists
        mock_readlink.side_effect = readlink

        blktap2.TapCtl = self.real_tapctl
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = \
            "pid=21457 minor=3 state=0 args=vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09"
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.return_value = mock_process

        # Act
        tapdisk = blktap2.Tapdisk.from_minor(3)

        # Assert
        self.assertIsNotNone(tapdisk)
        self.assertEqual(21457, tapdisk.pid)
        self.assertEqual(3, tapdisk.minor)
        self.assertEqual(
            "/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09",
            tapdisk.path)

    @mock.patch('blktap2.os.listdir', autospec=True)
    @mock.patch('blktap2.os.readlink', autospec=True)
    @mock.patch('blktap2.os.path.exists', autospec=True)
    def test_from_minor_not_found(self,mock_exists, mock_readlink, mock_listdir):
        # Arrange
        proc_paths = {
            '/proc': ['14378', '20947', '21457'],
            '/proc/21457/fd': ['4', '5']
        }

        mock_paths = {"/dev/xen/blktap-2/blktap3"}

        link_paths = {
            "/proc/14378/exe": OSError(errno.ENOENT, ""),
            "/proc/20947/exe": "/bin/bash",
            "/proc/21457/exe": "/usr/libexec/tapdisk",
            "/proc/21457/fd/4": OSError(errno.ENOENT, ""),
            "/proc/21457/fd/5": "/dev/xen/blktap-2/blktap4"}

        def exists(path):
            return path in mock_paths or path in link_paths.keys()

        def readlink(path):
            result = link_paths.get(path)

            if isinstance(result, Exception):
                raise result

            return result

        mock_listdir.side_effect = proc_paths.get
        mock_exists.side_effect = exists
        mock_readlink.side_effect = readlink

        # Act
        with self.assertRaises(blktap2.TapdiskNotRunning):
            blktap2.Tapdisk.from_minor(3)


class TestVDI(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.addCleanup(mock.patch.stopall)

        lock_patcher = mock.patch('blktap2.Lock', autospec=True)
        self.mock_lock = lock_patcher.start()

        target_driver_patcher = mock.patch(
            'blktap2.VDI.TargetDriver', name='MockTDClass')
        mock_target = target_driver_patcher.start()

        self.mock_session = mock.MagicMock(name='TestSessionMock')
        self.mock_session.xenapi.pool.get_all_records.return_value = {
            'OpaqueRef:74efcde1-8b53-47b1-aee5-ad6080ceca0d': {
                'restrictions': {}
            }
        }

        self.mock_target = mock.MagicMock(
            name='TestTargetDriver',
            autospec='blktap2.VDI.TargetDriver')
        mock_target.return_value = self.mock_target

        self.mock_target.get_vdi_type.return_value = VdiType.RAW

        def mock_handles(type_str):
            return type_str == 'udev'

        self.mock_target.vdi.sr.handles.side_effect = mock_handles
        self.mock_target.session = self.mock_session
        mock_target.session = self.mock_session
        self.caps: Set[str] = set()
        self.mock_target.has_cap.side_effect = self.get_caps

        self.vdi_uuid = str(uuid.uuid4())
        self.sr_uuid = str(uuid.uuid4())

        self.vdi = blktap2.VDI(self.vdi_uuid, mock_target, None)
        self.vdi.target.vdi.uuid = self.vdi_uuid

        phylink_patcher = mock.patch('blktap2.VDI.PhyLink')
        self.mock_phylink = phylink_patcher.start()
        self.mock_phylink.from_uuid.return_value = blktap2.VDI.PhyLink("dummy path")
        self.mock_phylink.readlink.side_effect = None

        log_patcher = mock.patch('blktap2.util.SMlog', autospec=True)
        self.mock_log = log_patcher.start()

        self.log_lines: List[str] = []
        def log_stderr(message, ident="SM", priority=syslog.LOG_INFO):
            self.log_lines.append(message)
            print(message, file=sys.stderr)

        self.mock_log.side_effect = log_stderr

        sm_vdi_patcher = mock.patch('blktap2.sm')
        self.mock_sm_vdi = sm_vdi_patcher.start()

        sr_patcher = mock.patch('SR.SR', autospec=True)
        self.mock_sr = sr_patcher.start()
        def from_uuid(_, sr_uuid):
            sr = mock.create_autospec('SR.SR')
            sr.path = os.path.join('/run/', sr_uuid)
            return sr
        self.mock_sr.from_uuid.side_effect = from_uuid

        vhdutil_patcher = mock.patch('vhdutil.VhdUtil', autospec=True)
        self.mock_vhdutil = vhdutil_patcher.start()

        mkdir_patcher = mock.patch('blktap2.os.mkdir', autospec=True)
        self.mock_mkdir = mkdir_patcher.start()

        exists_patcher = mock.patch("blktap2.util.pathexists")
        self.mock_exists = exists_patcher.start()

        unlink_patcher = mock.patch("blktap2.os.unlink")
        self.mock_unlink = unlink_patcher.start()

    def get_caps(self, name):
        return name in self.caps

    def test_tap_wanted_returns_true_for_udev_device(self):
        result = self.vdi.tap_wanted()

        self.assertEqual(True, result)

    def test_get_tap_type_returns_aio_for_udev_device(self):
        result = self.vdi.get_tap_type()

        self.assertEqual('aio', result)

    class NBDLinkForTest(blktap2.VDI.NBDLink):
        __name__ = "bob"

    @mock.patch('blktap2.VDI.NBDLink', autospec=NBDLinkForTest)
    @mock.patch('blktap2.VDI.NBDLink', autospec=NBDLinkForTest)
    def test_linknbd_not_called_for_no_tap(self, nbd_link2, nbd_link):
        self.vdi.linkNBD("blahblah", "yadayada")
        self.assertEqual(nbd_link.from_uuid.call_count, 0)

    @mock.patch('blktap2.VDI.NBDLink', autospec=NBDLinkForTest)
    @mock.patch('blktap2.VDI.NBDLink', autospec=NBDLinkForTest)
    def test_linknbd(self, nbd_link2, nbd_link):
        self.vdi.tap = blktap2.Tapdisk(123, 456, "blah", "blah", "blah")
        nbd_link.from_uuid.return_value = nbd_link2
        self.vdi.linkNBD("blahblah", "yadayada")
        expected_path = '/run/blktap-control/nbd%d.%d' % (123, 456)
        nbd_link.from_uuid.assert_called_with("blahblah", "yadayada")
        nbd_link2.mklink.assert_called_with(expected_path)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate(self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
                      mock_attach, mock_this_host, mock_sleep):
        """
        Test blktap2.VDI.activate, no cache, RW, success
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.return_value = {}
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")],
             any_order=True)
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating')],
            any_order=True)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_relink_retry(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        Test blktap2.VDI.activate, relinking, retry 1, success
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'
        self.mock_session.xenapi.VDI.get_sm_config.side_effect = [
            {'relinking': 'true'}, {}, {}]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")],
             any_order=True)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_pause_retry(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        Test blktap2.VDI.activate, paused, retry 1, success
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'
        self.mock_session.xenapi.VDI.get_sm_config.side_effect = [
            {'paused': 'true'}, {}, {}]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})
        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")],
             any_order=True)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_paused_while_tagging(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        Test blktap2.VDI.activate, paused, while tagging, success
        """
        host_uuid = str(uuid.uuid4())
        mock_this_host.return_value = host_uuid

        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'
        self.mock_session.xenapi.VDI.get_sm_config.side_effect = [
            {}, {'paused': 'true'}, {}, {}]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")],
             any_order=True)
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_has_calls(
            [mock.call('vref1', 'host_href1'),
             mock.call('vref1', 'activating')],
            any_order=True)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_relink_while_tagging(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        Test blktap2.VDI.activate, relinking, while tagging, retry 1, success
        """
        host_uuid = str(uuid.uuid4())
        mock_this_host.return_value = host_uuid

        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'
        self.mock_session.xenapi.VDI.get_sm_config.side_effect = [
            {}, {'relinking': 'true'}, {}, {}]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")],
             any_order=True)
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_has_calls(
            [mock.call('vref1', 'host_href1'),
             mock.call('vref1', 'activating')],
            any_order=True)

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_ro_already_activating_retry(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        If we're activating for read-only access, with someone else (let's
        say, another host in the pool) also being in the process of
        activating, should result in a retry.
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.return_value = {}
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'

        self.mock_session.xenapi.VDI.add_to_sm_config.side_effect = [
            XenAPI.Failure(['MAP_DUPLICATE_KEY', 'VDI', 'sm_config',
                            'href1', 'activating']),
            None,
            None
        ]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, False, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RO")])
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating')])

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_rw_already_activating_fail(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_attach, mock_this_host, mock_sleep):
        """
        If we're activating for read-write access, with someone else (let's
        say, another host in the pool) also being in the process of
        activating, should result in a failure.
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.side_effect = [
            {}, {'activating': 'True', 'host_href2': 'RO'}]
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'

        self.mock_session.xenapi.VDI.add_to_sm_config.side_effect = [
            XenAPI.Failure(['MAP_DUPLICATE_KEY', 'VDI', 'sm_config',
                            'href1', 'activating']),
        ]

        with self.assertRaises(xs_errors.SROSError) as srose:
            self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.assertEqual(46, srose.exception.errno)
        self.assertIn( 'MAP_DUPLICATE_KEY', str(srose.exception))

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.PhyLink', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_rw_unattached_activating_retry(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_phy, mock_attach,
            mock_this_host, mock_sleep):
        """
        An 'activating' key with no host key that clears before the stale
        threshold is another activate in progress, so retry and leave it.
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.return_value = {}
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'

        self.mock_session.xenapi.VDI.add_to_sm_config.side_effect = [
            XenAPI.Failure(['MAP_DUPLICATE_KEY', 'VDI', 'sm_config',
                            'vref1', 'activating']),
            None,
            None
        ]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_has_calls(
            [mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'activating', 'True'),
             mock.call('vref1', 'host_href1', "RW")])
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_called_once_with(
            'vref1', 'activating')

    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.VDI._attach', autospec=True)
    @mock.patch('blktap2.VDI.PhyLink', autospec=True)
    @mock.patch('blktap2.VDI.BackendLink', autospec=True)
    @mock.patch('blktap2.VDI.NBDLink', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    @mock.patch('blktap2.VDI._check_journal_coalesce_chain', autospec=True)
    def test_activate_rw_stale_activating_cleared(
            self, mock_checkjournalcoalesce, mock_tapdisk, mock_nbd_link, mock_backend,
            mock_phy, mock_attach,
            mock_this_host, mock_sleep):
        """
        An 'activating' key with no host key that persists past the stale
        threshold was left by an interrupted activate, so clear it and
        activate.
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.return_value = {}
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'

        duplicate = XenAPI.Failure(['MAP_DUPLICATE_KEY', 'VDI', 'sm_config',
                                    'vref1', 'activating'])
        self.mock_session.xenapi.VDI.add_to_sm_config.side_effect = \
            [duplicate] * blktap2.VDI.STALE_ACTIVATING_RETRIES + [None, None]

        self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        self.mock_session.xenapi.VDI.add_to_sm_config.assert_called_with(
            'vref1', 'host_href1', "RW")
        self.assertEqual(
            [mock.call('vref1', 'activating')] * 2,
            self.mock_session.xenapi.VDI.remove_from_sm_config.call_args_list)

    @mock.patch('blktap2.util.fistpoint.activate', autospec=True)
    @mock.patch('blktap2.time.sleep', autospec=True)
    @mock.patch('blktap2.util.get_this_host', autospec=True)
    @mock.patch('blktap2.Tapdisk')
    def test_activate_add_tag_fistpoint_leaves_activating(
            self, mock_tapdisk, mock_this_host, mock_sleep, mock_fist):
        """
        The blktap_activate_add_tag fistpoint, in exit mode, leaves the VDI
        with 'activating' and no host key, as an interrupted activate does.
        """
        mock_this_host.return_value = str(uuid.uuid4())

        self.mock_session.xenapi.VDI.get_sm_config.return_value = {}
        self.mock_session.xenapi.host.get_by_uuid.return_value = 'href1'
        self.mock_session.xenapi.VDI.get_by_uuid.return_value = 'vref1'
        mock_fist.side_effect = xs_errors.XenError(
            'FistPoint', opterr='blktap_activate_add_tag')

        with self.assertRaises(xs_errors.SROSError):
            self.vdi.activate(self.sr_uuid, self.vdi_uuid, True, {})

        mock_fist.assert_called_once_with(
            'blktap_activate_add_tag', self.sr_uuid)
        self.mock_session.xenapi.VDI.add_to_sm_config.assert_called_once_with(
            'vref1', 'activating', 'True')
        self.mock_session.xenapi.VDI.remove_from_sm_config.assert_not_called()

    def test_setup_cache_not_allowed(self):
        params = {'vdi_allow_caching': 'false'}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)

    def test_setup_cache_no_capability(self):
        params = {'vdi_allow_caching': 'true'}

        self.caps = {}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)

        self.assertIn('local caching not supported by this SR', self.log_lines[-1])

    def test_setup_cache_reset_no_cap(self):
        params = {'vdi_allow_caching': 'true',
                  'vdi_on_boot': 'reset'}

        self.caps = {"SR_CACHING"}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)

        self.assertIn('scratch mode not supported by this SR', self.log_lines[-1])

    def test_setup_cache_no_local_cache_sr(self):
        params = {'vdi_allow_caching': 'true'}

        self.caps = {"SR_CACHING"}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)

        self.assertIn('Local cache SR not specified, not enabling', self.log_lines[-1])

    def test_setup_cache_no_parent(self):
        local_cache_sr = str(uuid.uuid4())
        params = {'vdi_allow_caching': 'true',
                  'local_cache_sr': local_cache_sr}

        self.caps = {"SR_CACHING"}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)

        self.assertRegex(self.log_lines[-1], r'Parent VDI .* has parent, not enabling')

    @mock.patch('blktap2.Blktap', autospec=True)
    @mock.patch("blktap2.Tapdisk.launch_on_tap")
    @mock.patch("blktap2.Tapdisk.find_by_path")
    def test_setup_cache_success_prt_td_present(self, mock_find_by_path, mock_launch, mock_blktap):
        local_cache_sr = str(uuid.uuid4())
        params = {'vdi_allow_caching': 'true',
                  'local_cache_sr': local_cache_sr}

        self.caps = {"SR_CACHING"}

        mock_vdi_uuid = str(uuid.uuid4())
        mock_vdi = mock.create_autospec(blktap2.VDI)
        self.mock_target.vdi.sr.vdi.return_value = mock_vdi
        mock_vdi.parent = None
        mock_vdi.uuid = mock_vdi_uuid
        mock_vdi.path = "prt_path"

        # Return some sizes (all the same here)
        self.mock_vhdutil.return_value.getSizeVirt.return_value = 20 * 1024 * 1024

        prt_tapdisk = blktap2.Tapdisk(
            1457, 3, 'vhd', 'dummy', 1)
        # Find the parent, don't find the leaf
        prt_path = os.path.join('/run/', local_cache_sr, f'{mock_vdi_uuid}.vhdcache')
        paths = {
            prt_path: prt_tapdisk
        }
        def find_by_path(path):
            return paths.get(path)
        mock_find_by_path.side_effect = find_by_path

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)
        mock_launch.assert_called_once()

    @mock.patch('blktap2.Blktap', autospec=True)
    @mock.patch("blktap2.Tapdisk.launch_on_tap")
    @mock.patch("blktap2.Tapdisk.find_by_path")
    def test_setup_cache_success_no_prt_td_present(self, mock_find_by_path, mock_launch, mock_blktap):
        local_cache_sr = str(uuid.uuid4())
        params = {'vdi_allow_caching': 'true',
                  'local_cache_sr': local_cache_sr}

        self.caps = {"SR_CACHING"}

        mock_vdi_uuid = str(uuid.uuid4())
        mock_vdi = mock.create_autospec(blktap2.VDI)
        self.mock_target.vdi.sr.vdi.return_value = mock_vdi
        mock_vdi.parent = None
        mock_vdi.uuid = mock_vdi_uuid
        mock_vdi.path = "prt_path"

        # Return some sizes (all the same here)
        self.mock_vhdutil.return_value.getSizeVirt.return_value = 20 * 1024 * 1024

        # No existing tapdisk paths
        mock_find_by_path.return_value = {}

        self.vdi.setup_cache(self.sr_uuid, self.vdi_uuid, params)
        self.assertEqual(2, mock_launch.call_count)

    def test_remove_cache_no_cap(self):
        params = {'vdi_allow_caching': 'true'}
        self.caps = {}
        self.vdi.remove_cache(params)

    def test_remove_cache_no_local_cache_sr(self):
        params = {'vdi_allow_caching': 'true'}

        self.caps = {"SR_CACHING"}

        self.vdi.remove_cache(params)
        self.assertIn('Local cache SR not specified, ignore', self.log_lines[-1])

    def test_remove_cache_no_parent(self):
        local_cache_sr = str(uuid.uuid4())
        params = {'vdi_allow_caching': 'true',
                  'local_cache_sr': local_cache_sr}

        self.caps = {"SR_CACHING"}
        self.vdi.target.vdi.parent = None

        # Act
        self.vdi.remove_cache(params)

        # Assert
        self.assertRegex(self.log_lines[-1], r'No parent for VDI .* ignore')

    @mock.patch("blktap2.VDI._is_tapdisk_in_use")
    @mock.patch("blktap2.Tapdisk.shutdown")
    @mock.patch("blktap2.Tapdisk.find_by_path")
    def test_remove_cache_no_prt_use_teardown(self, mock_find_by_path, mock_shutdown, mock_in_use):
        local_cache_sr = str(uuid.uuid4())
        params = {'vdi_allow_caching': 'true',
                  'local_cache_sr': local_cache_sr}

        self.caps = {"SR_CACHING"}

        mock_vdi_uuid = str(uuid.uuid4())
        mock_vdi = mock.create_autospec(blktap2.VDI)
        self.mock_target.vdi.sr.vdi.return_value = mock_vdi
        mock_vdi.parent = None
        mock_vdi.uuid = mock_vdi_uuid
        mock_vdi.path = "prt_path"

        prt_tapdisk = blktap2.Tapdisk(
            1457, 3, 'vhd', 'dummy', 1)
        # Find the parent, don't find the leaf
        prt_path = os.path.join('/run/', local_cache_sr, f'{mock_vdi_uuid}.vhdcache')
        paths = {
            prt_path: prt_tapdisk
        }

        def find_by_path(path):
            return paths.get(path)

        mock_find_by_path.side_effect = find_by_path

        self.mock_exists.return_value = True
        mock_in_use.return_value = False

        # Act
        self.vdi.remove_cache(params)

        # Assert
        mock_shutdown.assert_called_once()

    def test_scsi_page_data(self):
        """
        Check that the scsi page data is correctly encoded
        """
        page_80 = base64.b64decode(self.vdi.xenstore_data["scsi/0x12/0x80"])
        page_83 = base64.b64decode(self.vdi.xenstore_data["scsi/0x12/0x83"])

        self.assertEqual(b'\x00\x80\x00\x12', page_80[:4])
        self.assertEqual(b'\x00\x83\x00\x31\x02\x01\x00\x2d', page_83[:8])
        self.assertEqual('XENSRC  ', page_83[8:16].decode())


class TestTapCtl(unittest.TestCase):
    @override
    def setUp(self) -> None:
        subprocess_patcher = mock.patch("blktap2.subprocess")
        self.mock_subprocess = subprocess_patcher.start()

        log_patcher = mock.patch('blktap2.util.SMlog', autospec=True)
        self.mock_log = log_patcher.start()
        self.mock_log.side_effect = self.log

        self.addCleanup(mock.patch.stopall)

    def log(self, message):
        print(message)

    def test_list_no_args(self):
        """
        TapCtl list no args
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = \
            "pid=705 minor=0 state=0 args=vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09"
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.return_value = mock_process

        results = blktap2.TapCtl.list()

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'list'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)
        self.assertEqual(1, len(results))
        self.assertEqual(705, results[0]['pid'])
        self.assertEqual(0, results[0]['minor'])
        self.assertEqual(0, results[0]['state'])
        self.assertEqual('vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09',
                         results[0]['args'])

    def test_list_pid_arg(self):
        """
        TapCtl list pid arg
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ""
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.return_value = mock_process

        attrs = {"pid": 705}

        results = blktap2.TapCtl.list( ** attrs)

        self.assertEqual(0, len(results))
        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        self.assertIn('-p 705', ' '.join(
            self.mock_subprocess.Popen.call_args[0][0]))

    def test_list_retry_eproto(self):
        """
        TapCtl list retry on eproto
        """
        mock_process1 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ""
        mock_process1.communicate.return_value = (stdout, "")
        mock_process1.returncode = errno.EPROTO
        mock_process2 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ""
        mock_process2.communicate.return_value = (stdout, "")
        mock_process2.returncode = 0

        self.mock_subprocess.Popen.side_effect = [
            mock_process1, mock_process2]

        results = blktap2.TapCtl.list()

        self.assertEqual(0, len(results))
        self.assertEqual(2, self.mock_subprocess.Popen.call_count)

    def test_list_eperm_failure(self):
        """
        TapCtl list failure on eperm
        """
        mock_process1 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = b""
        mock_process1.communicate.return_value = (stdout, "")
        mock_process1.returncode = errno.EPERM

        self.mock_subprocess.Popen.side_effect = [
            mock_process1]

        with self.assertRaises(blktap2.TapCtl.CommandFailure) as cf:
            blktap2.TapCtl.list()

        self.assertTrue(cf.exception.has_status)

    def test_list_signalled(self):
        """
        TapCtl list, exited signalled
        """
        mock_process1 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ""
        mock_process1.communicate.return_value = (stdout, "")
        mock_process1.returncode = -11

        self.mock_subprocess.Popen.side_effect = [
            mock_process1]

        with self.assertRaises(blktap2.TapCtl.CommandFailure) as cf:
            blktap2.TapCtl.list()

        self.assertTrue(cf.exception.has_signal)

    def test_allocate_no_path(self):
        """
        TapCtl allocate
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = '/dev/xen/blktap-2/tapdev1'
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.return_value = mock_process

        results = blktap2.TapCtl.allocate()

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'allocate'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)
        self.assertEqual('/dev/xen/blktap-2/tapdev1',
                         results)

    def test_free(self):
        """
        TapCtl free
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.free(1)

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'free', '-m', '1'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)

    def test_spawn(self):
        """
        TapCtl spawn
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = '22127'
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        pid = blktap2.TapCtl.spawn()

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'spawn'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)

        self.assertEqual(22127, pid)

    def test_spawn_retry_on_eperm(self):
        """
        TapCtl spawn, retry (CA-292268)
        """
        mock_process1 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process1.communicate.return_value = (stdout, "")
        mock_process1.returncode = errno.EPERM
        mock_process2 = mock.MagicMock(autospec='subprocess.Popen')
        stdout = '22127'
        mock_process2.communicate.return_value = (stdout, "")
        mock_process2.returncode = 0
        self.mock_subprocess.Popen.side_effect = [
            mock_process1, mock_process2]

        pid = blktap2.TapCtl.spawn()

        self.mock_subprocess.Popen.assert_called_with(
            ['/usr/sbin/tap-ctl', 'spawn'],
            close_fds=True, stdin=mock.ANY,
            stdout=mock.ANY, stderr=mock.ANY,
            universal_newlines=True)

        self.assertEqual(22127, pid)

    def test_spawn_fail_on_error(self):
        """
        TapCtl spawn, command failure
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = errno.EIO
        self.mock_subprocess.Popen.side_effect = [mock_process]

        with self.assertRaises(blktap2.TapCtl.CommandFailure) as cf:
            blktap2.TapCtl.spawn()

        self.assertEqual(errno.EIO, cf.exception.status)

    def test_attach(self):
        """
        TapCtl attach
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.attach(22127, 2)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl attach', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)

    def test_detach(self):
        """
        TapCtl detach
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.detach(22127, 2)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl detach', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)

    def test_close(self):
        """
        Tapctl close
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.close(22127, 2)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl close', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        # Close should have a timeout
        self.assertIn('-t 120', proc_args)
        # Not forced
        self.assertNotIn('-f', proc_args)

    def test_close_force(self):
        """
        Tapctl close, forced
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.close(22127, 2, force=True)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl close', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        # Close should have a timeout
        self.assertIn('-t 120', proc_args)
        # Forced
        self.assertIn('-f', proc_args)

    def test_pause(self):
        """
        TapCtl pause
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.pause(22127, 2)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl pause', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)

    def test_unpause(self):
        """
        TapCtl unpause
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.unpause(
            22127, 2, _type='vhd',
            _file='/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd')

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl unpause', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        self.assertIn('-a vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
                      '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-'
                      '05067fb84c09.vhd',
                      proc_args)

    def test_unpause_mirror(self):
        """
        TapCtl unpause, mirroring
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.unpause(22127, 2, mirror='nbd:mirror_vbd/10/xvda')

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl unpause', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        self.assertIn('-2 nbd:mirror_vbd/10/xvda', proc_args)

    def test_unpause_cbtlog(self):
        """
        TapCtl unpause, CBT logging
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        blktap2.TapCtl.unpause(
            22127, 2,
            cbtlog='/dev/VG_XenStorage-9bf5335b-7fef-298c-109c-'
            '1d12e931edfd/b76f0618-4dad-4b15-825f-b0b0fb006d67.cbtlog')

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl unpause', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        self.assertIn('-c /dev/VG_XenStorage-9bf5335b-7fef-298c-109c-'
                      '1d12e931edfd/b76f0618-4dad-4b15-825f'
                      '-b0b0fb006d67.cbtlog',
                      proc_args)

    def test_open(self):
        """
        TapCtl open
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {'timeout': 40}

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        self.assertIn('-a vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd',
                      proc_args)
        self.assertIn('-t 40', proc_args)

    def test_open_readonly(self):
        """
        TapCtl open, readonly
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {'rdonly': True}

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-R', proc_args)

    def test_open_secondary(self):
        """
        TapCtl open, readonly
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {'secondary': 'nbd:mirror_vbd/10/xvda'}

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-2 nbd:mirror_vbd/10/xvda', proc_args)

    def test_open_read_cache(self):
        """
        TapCtl open, read cache
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {'o_direct': False}

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-D', proc_args)

    def test_open_intellicache_leaf(self):
        """
        TapCtl open, intellicache leaf
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {
            'rdonly': False,
            'lcache': False,
            'existing_prt': 4,
            'secondary': None,
            'standby': False
        }

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-e 4', proc_args)

    def test_open_intellicache_leaf_non_persist(self):
        """
        TapCtl open, intellicache leaf, non-persistent
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {
            'rdonly': False,
            'lcache': False,
            'existing_prt': 4,
            'secondary': None,
            'standby': True
        }

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-e 4', proc_args)
        self.assertIn('-s', proc_args)

    def test_open_intellicache_parent(self):
        """
        TapCtl open, intellicache parent
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {
            'rdonly': False,
            'lcache': True,
        }

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-r', proc_args)

    def test_open_cbt_log(self):
        """
        TapCtl open, CBT logging
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = ''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {
            'cbtlog': ('/dev/VG_XenStorage-9bf5335b-7fef-298c-109c-'
                       '1d12e931edfd/b76f0618-4dad-4b15-825f'
                       '-b0b0fb006d67.cbtlog')
        }

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-C /dev/VG_XenStorage-9bf5335b-7fef-298c-109c-'
                      '1d12e931edfd/b76f0618-4dad-4b15-825f'
                      '-b0b0fb006d67.cbtlog',
                      proc_args)

    @mock.patch('blktap2.TapCtl._load_key')
    def test_open_encryption(self, mock_load_key):
        """
        TapCtl open, with encryption key
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = b''
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        options = {'key_hash':
                   '02ebc80e3322161efa5c6b3abe46acc'
                   '0ba1703c469b6d84424e1768e86a652e0',
                   'vdi_uuid': 'a7c0f37e-b7fb-4a44-a6fe-05067fb84c09'}

        rand_data = bytearray(os.urandom(1000000))
        mock_load_key.return_value = rand_data

        blktap2.TapCtl.open(
            22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

        mock_load_key.assert_called_with(
            '02ebc80e3322161efa5c6b3abe46acc'
            '0ba1703c469b6d84424e1768e86a652e0',
            'a7c0f37e-b7fb-4a44-a6fe-05067fb84c09')
        self.assertEqual(1, self.mock_subprocess.Popen.call_count)
        proc_args = ' '.join(self.mock_subprocess.Popen.call_args[0][0])
        self.assertIn('/usr/sbin/tap-ctl open', proc_args)
        self.assertIn('-p 22127', proc_args)
        self.assertIn('-m 2', proc_args)
        self.assertIn('-a vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
            '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd',
                      proc_args)
        self.assertIn('-E', proc_args)

    @mock.patch('blktap2.TapCtl._load_key')
    def test_open_encryption_nokey(self, mock_load_key):
        """
        TapCtl open, with encryption no key found
        """
        options = {'key_hash':
                   '02ebc80e3322161efa5c6b3abe46acc'
                   '0ba1703c469b6d84424e1768e86a652e0',
                   'vdi_uuid': 'a7c0f37e-b7fb-4a44-a6fe-05067fb84c09'}

        mock_load_key.return_value = None

        with self.assertRaises(util.SMException):
            blktap2.TapCtl.open(
                22127, 2, 'vhd', '/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-'
                '0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09.vhd', options)

    def test_stats(self):
        """
        TapCtl stats
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = '{ "name": "vhd:/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09", "secs": [ 688, 0 ], "images": [ { "name": "/dev/VG_XenStorage-2eeb9fd5-6545-8f0b-cf72-0378e413a31c/VHD-a7c0f37e-b7fb-4a44-a6fe-05067fb84c09", "hits": [ 688, 0 ], "fail": [ 0, 0 ], "driver": { "type": 4, "name": "vhd", "status": null } } ], "tap": { "minor": 0, "reqs": [ 35, 35 ], "kicks": [ 33, 28 ] }, "FIXME_enospc_redirect_count": 0, "nbd_mirror_failed": 0, "reqs_outstanding": 0, "read_caching": "false" }'
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        results = blktap2.TapCtl.stats(705, 0)

        self.assertIsNotNone(results)
        results_dict = json.loads(results)
        self.assertIn('name', results_dict)
        self.assertIn('secs', results_dict)
        self.assertIn('images', results_dict)
        self.assertIn('hits', results_dict['images'][0])
        self.assertIn('fail', results_dict['images'][0])

    def test_major(self):
        """
        TapCtl major
        """
        mock_process = mock.MagicMock(autospec='subprocess.Popen')
        stdout = '254'
        mock_process.communicate.return_value = (stdout, "")
        mock_process.returncode = 0
        self.mock_subprocess.Popen.side_effect = [mock_process]

        results = blktap2.TapCtl.major()

        self.assertEqual(254, results)


class TestTapPause(unittest.TestCase):
    @override
    def setUp(self):
        self.session = mock.MagicMock()
        self.session.xenapi.VDI.get_sm_config.return_value = {
            'host_OpaqueRef:a': 'RW', 'host_OpaqueRef:b': 'RW', 'host_OpaqueRef:c': 'RW'}
        patcher = mock.patch('blktap2.VDI.call_pluginhandler')
        self.mock_handler = patcher.start()
        self.addCleanup(patcher.stop)

    def test_all_paused(self):
        self.mock_handler.return_value = True

        self.assertTrue(blktap2.VDI.tap_pause(self.session, 'sr', 'vdi', failfast=True))

        self.assertEqual(self.mock_handler.call_args_list, [
            mock.call(self.session, 'OpaqueRef:a', 'sr', 'vdi', 'pause', failfast=True),
            mock.call(self.session, 'OpaqueRef:b', 'sr', 'vdi', 'pause', failfast=True),
            mock.call(self.session, 'OpaqueRef:c', 'sr', 'vdi', 'pause', failfast=True)])
        self.session.xenapi.VDI.add_to_sm_config.assert_called_once_with(
            self.session.xenapi.VDI.get_by_uuid.return_value, 'paused', 'true')
        self.session.xenapi.VDI.remove_from_sm_config.assert_not_called()

    def test_partial_pause_is_undone(self):
        # host b fails to pause: host a must not stay paused
        self.mock_handler.side_effect = lambda session, host, sr, vdi, action, *args, **kwargs: \
            not (host == 'OpaqueRef:b' and action == 'pause')

        self.assertFalse(blktap2.VDI.tap_pause(self.session, 'sr', 'vdi'))

        self.assertEqual(self.mock_handler.call_args_list, [
            mock.call(self.session, 'OpaqueRef:a', 'sr', 'vdi', 'pause', failfast=False),
            mock.call(self.session, 'OpaqueRef:b', 'sr', 'vdi', 'pause', failfast=False),
            mock.call(self.session, 'OpaqueRef:a', 'sr', 'vdi', 'unpause')])
        self.session.xenapi.VDI.remove_from_sm_config.assert_called_once_with(
            self.session.xenapi.VDI.get_by_uuid.return_value, 'paused')

    def test_failed_undo_keeps_paused_key(self):
        # host b fails to pause, host a to unpause: a is still paused
        self.mock_handler.side_effect = lambda session, host, sr, vdi, action, *args, **kwargs: \
            host != 'OpaqueRef:b' and action == 'pause'

        self.assertFalse(blktap2.VDI.tap_pause(self.session, 'sr', 'vdi'))

        self.session.xenapi.VDI.remove_from_sm_config.assert_not_called()


class TestTapUnpause(unittest.TestCase):
    @override
    def setUp(self):
        self.session = mock.MagicMock()
        self.session.xenapi.VDI.get_sm_config.return_value = {
            'paused': 'true',
            'host_OpaqueRef:a': 'RO', 'host_OpaqueRef:b': 'RO', 'host_OpaqueRef:c': 'RO'}
        patcher = mock.patch('blktap2.VDI.call_pluginhandler')
        self.mock_handler = patcher.start()
        self.addCleanup(patcher.stop)

    def test_unpause_all(self):
        self.mock_handler.return_value = True

        self.assertTrue(blktap2.VDI.tap_unpause(self.session, 'sr', 'vdi'))

        self.assertEqual(self.mock_handler.call_count, 3)
        self.session.xenapi.VDI.remove_from_sm_config.assert_called_once_with(
            self.session.xenapi.VDI.get_by_uuid.return_value, 'paused')

    def test_unpause_failure_unpauses_other_hosts(self):
        # host b fails to unpause: a and c must not stay paused
        self.mock_handler.side_effect = lambda session, host, *args, **kwargs: \
            host != 'OpaqueRef:b'

        self.assertFalse(blktap2.VDI.tap_unpause(self.session, 'sr', 'vdi', resize=True))

        self.assertEqual([c[0][1] for c in self.mock_handler.call_args_list],
                         ['OpaqueRef:a', 'OpaqueRef:b', 'OpaqueRef:c'])
        # b is still paused
        self.session.xenapi.VDI.remove_from_sm_config.assert_not_called()
        for c in self.mock_handler.call_args_list:
            self.assertEqual(c[1], {'resize': True})


class TestTapCheckResize(unittest.TestCase):
    def test_check_resize(self):
        session = mock.MagicMock()
        answers = {'OpaqueRef:a': 'True', 'OpaqueRef:b': 'its tapdisk is too old'}
        session.xenapi.host.call_plugin.side_effect = \
            lambda host, plugin, fn, args: answers[host]

        self.assertEqual(blktap2.VDI.tap_check_resize(
            session, 'sr', 'vdi', ['OpaqueRef:a', 'OpaqueRef:b']),
            {'OpaqueRef:b': 'its tapdisk is too old'})

        session.xenapi.host.call_plugin.assert_called_with(
            'OpaqueRef:b', 'tapdisk-pause', 'check_resize',
            {'sr_uuid': 'sr', 'vdi_uuid': 'vdi'})

    @mock.patch('blktap2.util.logException')
    def test_check_resize_call_failure(self, mock_log):
        session = mock.MagicMock()
        # Like an sm without check_resize on the host
        session.xenapi.host.call_plugin.side_effect = Exception('UNKNOWN_XENAPI_PLUGIN_FUNCTION')

        unsupported = blktap2.VDI.tap_check_resize(session, 'sr', 'vdi', ['OpaqueRef:a'])

        self.assertEqual(list(unsupported), ['OpaqueRef:a'])
        self.assertIn('update sm', unsupported['OpaqueRef:a'])


class TestCallPluginHandler(unittest.TestCase):
    def test_unpause_resize(self):
        session = mock.MagicMock()
        session.xenapi.host.call_plugin.return_value = 'True'

        self.assertTrue(blktap2.VDI.call_pluginhandler(
            session, 'host ref', 'sr uuid', 'vdi uuid', 'unpause', resize=True))

        session.xenapi.host.call_plugin.assert_called_once_with(
            'host ref', blktap2.PLUGIN_TAP_PAUSE, 'unpause',
            {'sr_uuid': 'sr uuid', 'vdi_uuid': 'vdi uuid', 'failfast': 'False',
             'resize': 'true'})
