from sm_typing import Any, Optional, Set, override

import errno
import os
import stat
import unittest
import unittest.mock as mock
import uuid
import xmlrpc.client

from xml.dom.minidom import parseString

import FileSR
import SR
import SRCommand
import testlib
import util
import cowutil
import xs_errors
from vditype import VdiType


class FakeFileVDI(FileSR.FileVDI):
    @override
    def load(self, uuid) -> None:
        if not self.vdi_type:
            self.vdi_type = VdiType.VHD
        extension = "raw" if self.vdi_type == "aio" else self.vdi_type
        self.cowutil = cowutil.getCowUtil(self.vdi_type)
        self.hidden = False
        self.path = os.path.join(self.sr.path, '%s.%s' % (
               uuid, extension))
        self.key_hash = None

def createFakeFileVDI(sr, vdi_uuid, vdi_type=VdiType.VHD):
    vdi = FakeFileVDI(sr, vdi_uuid)
    if vdi_type != VdiType.VHD:
        vdi.vdi_type = vdi_type
        vdi.load(vdi_uuid)
    return vdi


class TestFileVDI(unittest.TestCase):
    @override
    def setUp(self) -> None:
        startlog_patcher = mock.patch('FileSR.util.start_log_entry',
                                        autospec=True)
        self.mock_startlog = startlog_patcher.start()
        endlog_patcher = mock.patch('FileSR.util.end_log_entry',
                                      autospec=True)
        self.mock_endlog = endlog_patcher.start()
        pathlib_path_patcher = mock.patch("pathlib.Path", autospec=True)
        self.mock_pathlib_path = pathlib_path_patcher.start()
        os_link_patcher = mock.patch('FileSR.os.link', autospec=True)
        self.mock_os_link = os_link_patcher.start()
        os_stat_patcher = mock.patch('FileSR.os.stat')
        self.mock_os_stat = os_stat_patcher.start()
        os_rename_patcher = mock.patch('FileSR.os.rename', autospec=True)
        self.mock_os_rename = os_rename_patcher.start()
        os_unlink_patcher = mock.patch('FileSR.os.unlink', autospec=True)
        self.mock_os_unlink = os_unlink_patcher.start()
        pread_patcher = mock.patch('FileSR.util.pread')
        self.mock_pread = pread_patcher.start()
        gethidden_patcher = mock.patch('vhdutil.VhdUtil.getHidden')
        self.mock_gethidden = gethidden_patcher.start()

        fist_patcher = mock.patch('FileSR.util.FistPoint.is_active',
                                  autospec=True)
        self.mock_fist = fist_patcher.start()
        self.active_fists: Set[Any] = set()
        def active_fists():
            return self.active_fists

        def is_active(self, name):
            return name in active_fists()

        self.mock_fist.side_effect = is_active

        self.addCleanup(mock.patch.stopall)

    @mock.patch('os.lstat', autospec=True)
    def test_find_vhd_path(self, mock_os_stat):
        vdi_uuid = uuid.uuid4()
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, None)
        vdi.sr = sr
        mock_os_stat.side_effect = [os.stat_result((stat.S_IFREG, 0, 0, 0, 0, 0, 1024, 0, 0, 0))]

        found = vdi._resolve_vdi_context_from_path(vdi_uuid)

        self.assertTrue(found)
        expected_path = 'sr_path/%s.vhd' % vdi_uuid
        mock_os_stat.assert_called_with(expected_path)
        self.assertEqual(vdi.path, expected_path)

    @mock.patch('os.lstat', autospec=True)
    def test_find_raw_path(self, mock_os_stat):
        vdi_uuid = uuid.uuid4()
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, None)
        vdi.sr = sr
        mock_os_stat.side_effect = [
            OSError(errno.ENOENT),
            OSError(errno.ENOENT),
            os.stat_result((stat.S_IFREG, 0, 0, 0, 0, 0, 1024, 0, 0, 0))
        ]

        found = vdi._resolve_vdi_context_from_path(vdi_uuid)

        self.assertTrue(found)
        expected_path = 'sr_path/%s.raw' % vdi_uuid
        mock_os_stat.assert_called_with(expected_path)
        self.assertEqual(vdi.path, expected_path)

    @mock.patch('time.sleep', autospec=True)
    @mock.patch('os.lstat', autospec=True)
    def test_find_retry_vhd_path(self, mock_os_stat, sleep):
        vdi_uuid = uuid.uuid4()
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, None)
        vdi.sr = sr
        mock_os_stat.side_effect = [
            OSError(errno.ENOENT),
            OSError(errno.ENOENT),
            OSError(errno.ENOENT),
            OSError(errno.ENOENT),
            os.stat_result((stat.S_IFREG, 0, 0, 0, 0, 0, 1024, 0, 0, 0))
        ]

        found = vdi._resolve_vdi_context_from_path(vdi_uuid)

        self.assertTrue(found)
        expected_path = 'sr_path/%s.vhd' % vdi_uuid
        mock_os_stat.assert_called_with(expected_path)
        self.assertEqual(vdi.path, expected_path)

    @mock.patch('time.sleep', autospec=True)
    def test_find_not_found(self, sleep):
        vdi_uuid = uuid.uuid4()
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, None)
        vdi.sr = sr
        self.mock_os_stat.side_effect = OSError(errno.ENOENT)

        found = vdi._resolve_vdi_context_from_path(vdi_uuid)

        self.assertFalse(found)

    def decode_vdi_xml(self, vdi_xml):
        vdi = parseString(vdi_xml)

        return {
               x.getElementsByTagName('name')[0].firstChild.nodeValue:
               x.getElementsByTagName('value')[0].getElementsByTagName(
                    'string')[0].firstChild.nodeValue
               for x in vdi.getElementsByTagName('member')}

    @mock.patch('FileSR.util.gen_uuid')
    @mock.patch('vhdutil.VhdUtil.getParent')
    @mock.patch('FileSR.util.pathexists', autospec=True)
    @mock.patch('vhdutil.VhdUtil.getDepth', autospec=True)
    @mock.patch('FileSR.blktap2', autospec=True)
    def test_clone_success(self, mock_blktap, mock_getDepth, mock_pathexists,
                            mock_getParent, mock_uuid):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid)
        vdi.sr = sr

        mock_getDepth.return_value = 1
        mock_pathexists.return_value = True
        new_vdi_uuid = str(uuid.uuid4())
        clone_vdi_uuid = str(uuid.uuid4())
        mock_uuid.side_effect = [clone_vdi_uuid, new_vdi_uuid]
        grandp_uuid = str(uuid.uuid4())

        mock_getParent.side_effect = [new_vdi_uuid, new_vdi_uuid, grandp_uuid]

        # Act
        clone_xml = vdi.clone(sr_uuid, vdi_uuid)

        # Assert
        clone_vdi = self.decode_vdi_xml(clone_xml)

        self.assertEqual(clone_vdi_uuid, clone_vdi['uuid'])
        self.mock_os_link.assert_called_with(
               'sr_path/%s.vhd' % vdi_uuid,
               'sr_path/%s.vhd' % new_vdi_uuid)
        self.assertEqual(0, self.mock_os_unlink.call_count)
        self.mock_os_rename.assert_has_calls([
               mock.call('sr_path/%s.vhd.new' % vdi_uuid,
                         'sr_path/%s.vhd' % vdi_uuid)])

    @mock.patch('FileSR.util.gen_uuid')
    @mock.patch('vhdutil.VhdUtil.getParent')
    @mock.patch('FileSR.util.pathexists', autospec=True)
    @mock.patch('vhdutil.VhdUtil.getDepth', autospec=True)
    @mock.patch('FileSR.blktap2', autospec=True)
    def test_clone_no_links_success(
            self, mock_blktap, mock_getDepth, mock_pathexists,
            mock_getParent, mock_uuid):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        sr._check_hardlinks.return_value = False
        vdi = createFakeFileVDI(sr, vdi_uuid)
        vdi.sr = sr

        mock_getDepth.return_value = 1
        mock_pathexists.return_value = True
        new_vdi_uuid = str(uuid.uuid4())
        clone_vdi_uuid = str(uuid.uuid4())
        mock_uuid.side_effect = [clone_vdi_uuid, new_vdi_uuid]
        grandp_uuid = str(uuid.uuid4())

        mock_getParent.side_effect = [new_vdi_uuid, new_vdi_uuid, grandp_uuid]

        # Act
        clone_xml = vdi.clone(sr_uuid, vdi_uuid)

        # Assert
        clone_vdi = self.decode_vdi_xml(clone_xml)

        self.assertEqual(clone_vdi_uuid, clone_vdi['uuid'])
        self.assertEqual(0, self.mock_os_link.call_count)
        self.assertEqual(0, self.mock_os_unlink.call_count)
        self.mock_os_rename.assert_has_calls([
            mock.call('sr_path/%s.vhd' % vdi_uuid,
                      'sr_path/%s.vhd' % new_vdi_uuid),
            mock.call('sr_path/%s.vhd.new' % vdi_uuid,
                      'sr_path/%s.vhd' % vdi_uuid)])

    @mock.patch('FileSR.FileVDI._snap')
    @mock.patch('FileSR.util.gen_uuid')
    @mock.patch('vhdutil.VhdUtil.getParent')
    @mock.patch('FileSR.util.pathexists', autospec=True)
    @mock.patch('vhdutil.VhdUtil.getDepth', autospec=True)
    @mock.patch('FileSR.blktap2', autospec=True)
    def test_clone_nospace_snap_1(
               self, mock_blktap, mock_getDepth, mock_pathexists,
               mock_getParent, mock_uuid, mock_snap):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid)
        vdi.sr = sr

        mock_getDepth.return_value = 1
        mock_pathexists.return_value = True
        new_vdi_uuid = str(uuid.uuid4())
        clone_vdi_uuid = str(uuid.uuid4())
        mock_uuid.side_effect = [clone_vdi_uuid, new_vdi_uuid]
        grandp_uuid = str(uuid.uuid4())

        mock_snap.side_effect = [util.CommandException(errno.ENOSPC)]

        real_stat = os.stat

        def my_stat(tgt):
            if tgt.endswith('.vhd'):
                return os.stat_result((stat.S_IFREG, 0, 0, 2, 0, 0, 1024, 0, 0, 0))
            return real_stat(tgt)

        # Act
        with self.assertRaises(xs_errors.SROSError), \
                mock.patch('FileSR.os.stat') as mock_stat:
            mock_stat.side_effect = my_stat
            clone_xml = vdi.clone(sr_uuid, vdi_uuid)

        # Assert
        self.mock_os_link.assert_called_with(
               'sr_path/%s.vhd' % vdi_uuid,
               'sr_path/%s.vhd' % new_vdi_uuid)
        self.assertEqual(2, self.mock_os_unlink.call_count)
        self.assertEqual(1, mock_snap.call_count)
        self.assertEqual(0, self.mock_os_rename.call_count)

    @mock.patch('FileSR.FileVDI._snap')
    @mock.patch('FileSR.util.gen_uuid')
    @mock.patch('vhdutil.VhdUtil.getParent')
    @mock.patch('FileSR.util.pathexists', autospec=True)
    @mock.patch('vhdutil.VhdUtil.getDepth', autospec=True)
    @mock.patch('FileSR.blktap2', autospec=True)
    def test_clone_nospace_snap_2(
               self, mock_blktap, mock_getDepth, mock_pathexists,
               mock_getParent, mock_uuid, mock_snap):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid)
        vdi.sr = sr

        mock_getDepth.return_value = 1
        mock_pathexists.return_value = True
        new_vdi_uuid = str(uuid.uuid4())
        clone_vdi_uuid = str(uuid.uuid4())
        mock_uuid.side_effect = [clone_vdi_uuid, new_vdi_uuid]
        grandp_uuid = str(uuid.uuid4())

        mock_snap.side_effect = [None, util.CommandException(errno.ENOSPC)]
        self.mock_gethidden.return_value = False

        real_stat = os.stat

        def my_stat(tgt):
            if tgt.endswith('.vhd'):
                return os.stat_result((stat.S_IFREG, 0, 0, 1, 0, 0, 1024, 0, 0, 0))
            return real_stat(tgt)

        # Act
        with self.assertRaises(xs_errors.SROSError), \
                mock.patch('FileSR.os.stat') as mock_stat:
            mock_stat.side_effect = my_stat
            clone_xml = vdi.clone(sr_uuid, vdi_uuid)

        # Assert
        self.mock_os_link.assert_called_with(
               'sr_path/%s.vhd' % vdi_uuid,
               'sr_path/%s.vhd' % new_vdi_uuid)
        self.assertEqual(1, self.mock_os_unlink.call_count)
        self.assertEqual(2, mock_snap.call_count)
        self.mock_os_rename.assert_has_calls([
               mock.call('sr_path/%s.vhd.new' % vdi_uuid,
                         'sr_path/%s.vhd' % vdi_uuid),
               mock.call('sr_path/%s.vhd' % new_vdi_uuid,
                         'sr_path/%s.vhd' % vdi_uuid)])

    def test_reset_leaf_no_parent(self):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid, VdiType.VHD)
        vdi.cowutil = mock.MagicMock()
        vdi.cowutil.hasParent.return_value = False

        # Act
        with self.assertRaises(util.SMException) as context:
            vdi.reset_leaf(sr_uuid, vdi_uuid)

        # Assert
        self.assertEqual(
            str(context.exception),
            f"ERROR: VDI {vdi_uuid} has no parent, will not reset contents")
        vdi.cowutil.killData.assert_not_called()

    def test_create_vdi_vhd(self):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid, VdiType.VHD)

        # Act
        vdi.create(sr_uuid, vdi_uuid, 20 * 1024 * 1024)

        # Assert
        expected_path = f"sr_path/{vdi_uuid}.vhd"
        self.mock_pread.assert_has_calls([
            mock.call(["/usr/bin/vhd-util", "create", "--debug", "-n", expected_path, "-s", "20"], quiet=False, text=True),
            mock.call(["/usr/bin/vhd-util", "query", "--debug", "-v", "-n", expected_path], quiet=False, text=True)])

    @mock.patch('builtins.open', new_callable=mock.mock_open())
    def test_create_vdi_raw(self, mock_open):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, vdi_uuid, VdiType.RAW)

        # Act
        vdi.create(sr_uuid, vdi_uuid, 20 * 1024 * 1024)

        # Assert
        expected_path = f"sr_path/{vdi_uuid}.raw"
        mock_open.assert_called_with(expected_path, 'w')

    @mock.patch("FileSR.util.pathexists", autospec=True)
    @mock.patch("FileSR.os.chdir", autospec=True)
    def test_vdi_load_vhd(self, mock_chdir, mock_pathexists):
        # Arrange
        self.mock_pread.return_value = """10240
10240
/dev/VG_XenStorage-602fa2e9-2f9e-84af-ac1d-de4616cdcccb/VHD-155a6d00-2f70-411f-9bc7-3fa51fa543ca has no parent
hidden: 0
10240
"""
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        srcmd = mock.MagicMock(SRCommand)
        srcmd.cmd = "vdi_create"
        srcmd.dconf = {}
        srcmd.params = {
            'command': 'vdi_create',
            'vdi_sm_config': {
                'image-format': 'vhd'
            },
        }
        sr = FakeSharedFileSR(srcmd, sr_uuid)
        vdi = FileSR.FileVDI(sr, vdi_uuid)
        vdi.vdi_type = VdiType.VHD
        mock_pathexists.return_value = True

        # Act
        vdi.load(vdi_uuid)

        # Assert
        sr_path = f"/var/run/sr-mount/{sr_uuid}"
        mock_chdir.assert_has_calls([
            mock.call(sr_path),
            mock.call(sr_path)])

    @mock.patch("FileSR.util.pathexists", autospec=True)
    def test_vdi_generate_config(self, mock_pathexists):
        # Arrange
        sr_uuid = str(uuid.uuid4())
        vdi_uuid = str(uuid.uuid4())
        srcmd = mock.MagicMock(SRCommand)
        srcmd.cmd = "vdi_create"
        srcmd.dconf = {}
        srcmd.params = {
            'command': 'vdi_create'
        }
        sr = FakeSharedFileSR(srcmd, sr_uuid)
        vdi = createFakeFileVDI(sr, vdi_uuid)
        mock_pathexists.return_value = True

        # Act
        response = vdi.generate_config(sr_uuid, vdi_uuid)

        # Assert
        xml_response = xmlrpc.client.loads(response)
        self.assertIsNotNone(xml_response)
        config = xmlrpc.client.loads(xml_response[0][0])[0][0]
        self.assertEqual(sr_uuid, config['sr_uuid'])
        self.assertEqual(vdi_uuid, config['vdi_uuid'])
        self.assertEqual("vdi_attach_from_config",
                         config['command'])

    def create_resize_vdi(self):
        sr = mock.MagicMock()
        sr.path = "sr_path"
        vdi = createFakeFileVDI(sr, 'some VDI UUID')
        vdi.sr = sr
        vdi.session = mock.MagicMock()
        vdi.exists = True
        vdi.size = 10 * 1024 * 1024 * 1024
        vdi.cowutil = mock.MagicMock()
        vdi.cowutil.validateAndRoundImageSize.side_effect = lambda size: size
        vdi.cowutil.getSizeVirt.return_value = 12 * 1024 * 1024 * 1024
        vdi._db_update = mock.MagicMock()
        return vdi

    @mock.patch('VDI.VDI.resize_cbt')
    def test_resize(self, mock_resize_cbt):
        vdi = self.create_resize_vdi()

        vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        # The journal is in the SR, not in the current directory
        vdi.cowutil.setSizeVirt.assert_called_once_with(
            vdi.path, 12 * 1024 * 1024 * 1024,
            os.path.join('sr_path', FileSR.JOURNAL_FILE_PREFIX + vdi.uuid))
        self.assertEqual(vdi.size, 12 * 1024 * 1024 * 1024)
        mock_resize_cbt.assert_called_once_with(
            vdi.sr.uuid, vdi.uuid, 12 * 1024 * 1024 * 1024)

    def test_resize_failure_reverts(self):
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        self.assertEqual(e.exception.errno, 79)  # VDISize
        vdi.cowutil.revert.assert_called_once_with(
            vdi.path, os.path.join('sr_path', FileSR.JOURNAL_FILE_PREFIX + vdi.uuid))

    # Nothing left in the SR, os.stat() is mocked for the rest
    @mock.patch('FileSR.util.pathexists', autospec=True,
                side_effect=lambda path: not path.startswith('sr_path'))
    def test_resize_revert_failure_keeps_error(self, mock_exists):
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)
        # vhd-util already reverted and removed the journal
        vdi.cowutil.revert.side_effect = util.CommandException(2)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        self.assertEqual(e.exception.errno, 79)  # VDISize
        mock_exists.assert_any_call(
            os.path.join('sr_path', FileSR.JOURNAL_FILE_PREFIX + vdi.uuid))

    @mock.patch('FileSR.util.pathexists', autospec=True, return_value=True)
    def test_resize_revert_failure_with_journal(self, mock_exists):
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)
        # vhd-util couldn't revert, and neither could we
        vdi.cowutil.revert.side_effect = util.CommandException(2)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('may be damaged', str(e.exception))

    @mock.patch('FileSR.util.time.sleep', autospec=True)
    @mock.patch('FileSR.util.pathexists', autospec=True,
                side_effect=util.CommandException(errno.EIO))
    def test_resize_revert_failure_journal_unknown(self, mock_exists, mock_sleep):
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)
        vdi.cowutil.revert.side_effect = util.CommandException(2)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        # The journal may be there
        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('may be damaged', str(e.exception))

    def test_resize_rounded_to_current_size(self):
        vdi = self.create_resize_vdi()
        # The request rounds to the current size: nothing to do
        vdi.cowutil.validateAndRoundImageSize.side_effect = lambda size: vdi.size

        vdi.resize('some SR UUID', vdi.uuid, vdi.size + 1)

        vdi.cowutil.setSizeVirt.assert_not_called()

    def mock_online(self, attached=True):
        """Patch what an online resize calls, return the pause mock."""
        patches = {
            'attached': mock.patch('FileSR.util.get_hosts_attached_on', autospec=True,
                                   return_value=['host ref'] if attached else []),
            'check': mock.patch('blktap2.VDI.tap_check_resize', return_value={}),
            'pause': mock.patch('blktap2.VDI.tap_pause', return_value=True),
            'unpause': mock.patch('blktap2.VDI.tap_unpause', return_value=True),
            'resize_cbt': mock.patch('VDI.VDI.resize_cbt'),
        }
        mocks = {}
        for name, patcher in patches.items():
            mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        return mocks

    def test_resize_detached(self):
        mocks = self.mock_online(attached=False)
        vdi = self.create_resize_vdi()

        vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        mocks['check'].assert_not_called()
        mocks['pause'].assert_not_called()
        self.assertEqual(vdi.size, 12 * 1024 * 1024 * 1024)

    def test_resize_attached(self):
        mocks = self.mock_online()
        vdi = self.create_resize_vdi()

        manager = mock.Mock()
        manager.attach_mock(mocks['check'], 'check')
        manager.attach_mock(mocks['pause'], 'pause')
        manager.attach_mock(vdi.cowutil.setSizeVirt, 'setSizeVirt')
        manager.attach_mock(mocks['resize_cbt'], 'resize_cbt')
        manager.attach_mock(mocks['unpause'], 'unpause')

        vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        # resize_cbt() writes the new bitmap size before tapdisk reopens it
        self.assertEqual(
            [c[0] for c in manager.mock_calls],
            ['check', 'pause', 'setSizeVirt', 'resize_cbt', 'unpause'])
        mocks['check'].assert_called_once_with(
            vdi.session, 'some SR UUID', vdi.uuid, ['host ref'])
        mocks['unpause'].assert_called_once_with(
            vdi.session, 'some SR UUID', vdi.uuid, resize=True)

    @mock.patch('FileSR.util.pathexists', autospec=True, return_value=True)
    def test_resize_attached_revert_failure_stays_paused(self, mock_exists):
        mocks = self.mock_online()
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)
        vdi.cowutil.revert.side_effect = util.CommandException(2)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        # The tapdisks must not reopen a damaged image
        self.assertEqual(e.exception.errno, 46)  # VDIUnavailable
        self.assertIn('may be damaged', str(e.exception))
        self.assertIn('the VDI stays paused', str(e.exception))
        mocks['unpause'].assert_not_called()

    @mock.patch('FileSR.util.time.sleep', autospec=True)
    @mock.patch('FileSR.util.pathexists', autospec=True,
                side_effect=util.CommandException(errno.EIO))
    def test_resize_attached_journal_unknown_stays_paused(self, mock_exists, mock_sleep):
        mocks = self.mock_online()
        vdi = self.create_resize_vdi()
        vdi.cowutil.setSizeVirt.side_effect = util.CommandException(1)
        vdi.cowutil.revert.side_effect = util.CommandException(2)

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize('some SR UUID', vdi.uuid, 12 * 1024 * 1024 * 1024)

        # The journal may be there: don't reopen the image
        self.assertIn('the VDI stays paused', str(e.exception))
        mocks['unpause'].assert_not_called()


class FakeSharedFileSR(FileSR.SharedFileSR):
    """
    Test SR class for SharedFileSR
    """

    @override
    def load(self, sr_uuid) -> None:
        self.path = os.path.join(SR.MOUNT_BASE, sr_uuid)
        self.lock = None # type: ignore

    @override
    def attach(self, sr_uuid) -> None:
        self._check_writable()
        self._check_hardlinks()

    @override
    def _read_hardlink_conf(self) -> Optional[bool]:
        return None

class TestShareFileSR(unittest.TestCase):
    """
    Tests for common Shared File SR operations
    """
    TEST_SR_REF = "test_sr_ref"
    ERROR_524 = "Unknown error 524"

    @override
    def setUp(self) -> None:
        pread_patcher = mock.patch('FileSR.util.pread')
        self.mock_pread = pread_patcher.start()

        util_patcher = mock.patch('FileSR.util', autospec=True)
        self.mock_util = util_patcher.start()

        link_patcher = mock.patch('FileSR.os.link')
        self.mock_link = link_patcher.start()

        unlink_patcher = mock.patch('FileSR.util.force_unlink')
        self.mock_unlink = unlink_patcher.start()

        lock_patcher = mock.patch('FileSR.lock.Lock')
        self.mock_lock = lock_patcher.start()

        lock_patcher_cleanup = mock.patch('cleanup.lock.Lock')
        self.mock_lock_cleanup = lock_patcher_cleanup.start()

        xapi_patcher = mock.patch('SR.XenAPI')
        self.mock_xapi = xapi_patcher.start()
        self.mock_session = mock.MagicMock()
        self.mock_xapi.xapi_local.return_value = self.mock_session

        getAllInfoFromVG_patcher = mock.patch('vhdutil.VhdUtil.getAllInfoFromVG')
        self.mock_getAllInfoFromVG = getAllInfoFromVG_patcher.start()
        glob_patcher = mock.patch("FileSR.glob", autospec=True)
        self.mock_glob = glob_patcher.start()

        self.session_ref = "dummy_session"

        self.addCleanup(mock.patch.stopall)

        self.sr_uuid = str(uuid.uuid4())

    def create_test_sr(self):
        srcmd = mock.Mock()
        srcmd.dconf = {}
        srcmd.params = {'command': "some_command",
                        'session_ref': self.session_ref,
                        'sr_ref': TestShareFileSR.TEST_SR_REF}
        return FakeSharedFileSR(srcmd, self.sr_uuid)

    def test_attach_success(self):
        """
        Attach SR on FS with expected features
        """
        test_sr = self.create_test_sr()

        with mock.patch('FileSR.open'):
            test_sr.attach(self.sr_uuid)

        # Assert
        self.assertEqual(0, self.mock_session.xenapi.message.create.call_count)

    def test_attach_link_fail(self):
        """
        Attach SR on FS with no hardlinks
        """
        test_sr = self.create_test_sr()

        self.mock_link.side_effect = OSError(524, TestShareFileSR.ERROR_524)

        # Act
        with mock.patch('FileSR.open'):
            test_sr.attach(self.sr_uuid)

        # Assert
        self.mock_session.xenapi.message.create.assert_called_with(
            'sr_does_not_support_hardlinks', 2, "SR", self.sr_uuid, mock.ANY)

    def test_attach_fist_active(self):
        """
        Attach SR with FIST point active to set no hardlinks
        """
        # Arrange
        test_sr = self.create_test_sr()
        self.mock_util.fistpoint.activate_custom_fn.side_effect = OSError(524, TestShareFileSR.ERROR_524)

        # Act
        with mock.patch('FileSR.open'):
            test_sr.attach(self.sr_uuid)

        # Assert
        self.mock_session.xenapi.message.create.assert_called_with(
            'sr_does_not_support_hardlinks', 2, "SR", self.sr_uuid, mock.ANY)

    def test_attach_not_writable(self):
        test_sr = self.create_test_sr()

        with mock.patch('FileSR.open') as mock_open:
            mock_open.side_effect = OSError

            with self.assertRaises(xs_errors.SROSError) as cm:
                test_sr.attach(self.sr_uuid)

            self.assertEqual("The file system for SR cannot be written to.",
                             str(cm.exception))

    def test_scan_load_vdis_scan_list_differ(self):
        """
            Load the SR VDIs
        """
        # Arrange
        test_sr = self.create_test_sr()

        self.mock_util.pathexists.return_value = True
        self.mock_util.ismount.return_value = True

        vdi1_uuid = str(uuid.uuid4())
        vdi1_info = cowutil.CowImageInfo(vdi1_uuid)
        vdi1_info.error = False
        vdi1_info.path = f"sr_path/{vdi1_uuid}.vhd"
        test_vhds = {
            vdi1_uuid: vdi1_info
        }
        self.mock_glob.glob.return_value = []

        self.mock_getAllInfoFromVG.return_value = test_vhds

        # Act
        test_sr.scan(self.sr_uuid)

        # Assert
        self.assertEqual(1, len(test_sr.vdis))

class TestFileSR(unittest.TestCase):
    @override
    def setUp(self) -> None:
        pread_patcher = mock.patch('FileSR.util.pread')
        self.mock_pread = pread_patcher.start()

        sr_init_patcher = mock.patch('SR.SR.__init__')
        def fake_sr_init(self, srcmd, sr_uuid):
            self.sr_ref = False
            self.dconf = None
        self.mock_sr_init = sr_init_patcher.start()
        self.mock_sr_init.side_effect = fake_sr_init

        checkmount_patcher = mock.patch('FileSR.FileSR._checkmount')
        self.mock_filesr_checkmount = checkmount_patcher.start()
        self.mock_filesr_checkmount.return_value = False

    def test_attach_does_nothing_if_already_mounted(self):

        self.mock_filesr_checkmount.return_value = True
        sr = FileSR.FileSR(None, None)
        sr.attach(None)
        self.assertTrue(sr.attached)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_will_mount_if_not_already_mounted(self, mock_chmod, mock_util_makedirs):

        mount_dst = "pancakes"
        mount_src = "strawberries"

        sr = FileSR.FileSR(None, None)

        sr.path = mount_dst
        sr.remotepath = mount_src
        sr.attach(None)

        self.assertTrue(sr.attached)

        mount_args = self.mock_pread.call_args[0][0]
        self.assertIn(mount_src, mount_args)
        self.assertIn(mount_dst, mount_args)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_will_ignore_mkdir_error_if_dir_already_exists(self, mock_chmod, mock_util_makedirs):
        sr = FileSR.FileSR(None, None)

        def fake_makedirs(path, mode):
            raise util.CommandException(errno.EEXIST)
        mock_util_makedirs.side_effect = fake_makedirs
        sr.path = "pancakes"
        sr.remotepath = "strawberries"
        sr.attach(None)

        self.assertTrue(sr.attached)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    def test_attach_will_rethrow_any_oserrors_on_mkdir(self, mock_util_makedirs):
        sr = FileSR.FileSR(None, None)

        def fake_makedirs(path, mode):
            raise util.CommandException(errno.ENOMEM)
        mock_util_makedirs.side_effect = fake_makedirs

        sr.path = "pancakes"

        with self.assertRaises(xs_errors.SROSError):
            sr.attach(None)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    def test_attach_will_rethrow_any_oserrors_on_mount(self, mock_util_makedirs):
        sr = FileSR.FileSR(None, None)

        def fake_pread(cmd):
            raise util.CommandException(errno.ENOMEM)
        self.mock_pread.side_effect = fake_pread

        sr.path = "pancakes"
        sr.remotepath = "blueberries"

        with self.assertRaises(xs_errors.SROSError):
            sr.attach(None)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_will_mkdir_with_closed_mode(self, mock_chmod, mock_util_makedirs):
        dst_path = "pancakes"
        sr = FileSR.FileSR(None, None)

        sr.path = dst_path
        sr.remotepath = "strawberries"
        sr.attach(None)

        mock_util_makedirs.assert_called_with(dst_path, mode=0o700)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_will_bind_mount_by_default(self, mock_chmod, mock_util_makedirs):

        mount_dst = "pancakes"
        mount_src = "strawberries"
        sr = FileSR.FileSR(None, None)

        sr.path = mount_dst
        sr.remotepath = mount_src
        sr.attach(None)

        self.assertTrue(sr.attached)
        self.assertEqual(1, len(self.mock_pread.mock_calls))

        mount_args = self.mock_pread.call_args[0][0]
        self.assertIn("--bind", mount_args)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_can_do_non_bind_mount(self, mock_chmod, mock_util_makedirs):

        mount_dst = "pancakes"
        mount_src = "strawberries"
        sr = FileSR.FileSR(None, None)

        sr.path = mount_dst
        sr.remotepath = mount_src
        sr.attach_and_bind(None, bind=False)

        self.assertTrue(sr.attached)

        mount_args = self.mock_pread.call_args[0][0]
        self.assertNotIn("--bind", mount_args)

    @mock.patch("FileSR.util.makedirs", autospec=True)
    @mock.patch("FileSR.os.chmod", autospec=True)
    def test_attach_will_chmod_the_mount_point(self, mock_chmod, mock_util_makedirs):

        mount_dst = "pancakes"
        mount_src = "strawberries"
        sr = FileSR.FileSR(None, None)

        sr.path = mount_dst
        sr.remotepath = mount_src
        sr.attach(None)

        mock_chmod.assert_called_with(mount_dst, mode=0o700)

    @mock.patch('FileSR.lock.Lock', autospec=True)
    @mock.patch('SRCommand.SRCommand._run', autospec=True)
    def test_vdi_resize_takes_sr_lock(self, mock_run, mock_lock):
        sr_uuid = str(uuid.uuid4())
        sr = FileSR.FileSR(None, sr_uuid)
        sr.uuid = sr_uuid
        sr.dconf = {'location': '/some/path'}
        sr.load(sr_uuid)
        sr.vdi = mock.MagicMock()
        sr.cleanup = mock.MagicMock()
        sr_lock = mock_lock.return_value

        def check_locked(srcmd, sr, target):
            sr_lock.acquire.assert_called_once_with()
            sr_lock.release.assert_not_called()
        mock_run.side_effect = check_locked

        srcmd = SRCommand.SRCommand(FileSR.DRIVER_INFO)
        srcmd.cmd = 'vdi_resize'
        srcmd.vdi_uuid = str(uuid.uuid4())

        srcmd._run_locked(sr)

        mock_run.assert_called_once()
        sr_lock.release.assert_called_once_with()
