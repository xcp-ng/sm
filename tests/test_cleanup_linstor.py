import unittest
from unittest import mock

import cleanup
import util

VDI_UUID = '11111111-1111-1111-1111-111111111111'
PARENT_UUID = '22222222-2222-2222-2222-222222222222'
OTHER_UUID = '33333333-3333-3333-3333-333333333333'


def new_linstor_sr():
    # The constructor needs XAPI and LINSTOR: only set what the tested
    # methods use.
    sr = object.__new__(cleanup.LinstorSR)
    sr.uuid = 'sr-uuid'
    sr.xapi = mock.Mock()
    sr._linstor = mock.Mock()
    sr.journaler = mock.Mock()
    return sr


class TestCheckCachedParentMatchesImage(unittest.TestCase):
    def vdi(self, image_parent, tree_parent):
        vdi = object.__new__(cleanup.LinstorVDI)
        vdi.sr = new_linstor_sr()
        vdi.uuid = VDI_UUID
        vdi.linstorcowutil = mock.Mock()
        vdi.linstorcowutil.get_parent.return_value = image_parent
        if tree_parent:
            vdi.parent = mock.Mock()
            vdi.parent.uuid = tree_parent
        else:
            vdi.parent = None
        return vdi

    def test_same_parent(self):
        vdi = self.vdi(PARENT_UUID, PARENT_UUID)
        vdi._checkCachedParentMatchesImage()
        vdi.linstorcowutil.get_parent.assert_called_once_with(VDI_UUID)
        vdi.sr._linstor.invalidate_volume_image_info.assert_not_called()

    def test_other_parent_cancels(self):
        for image_parent in (OTHER_UUID, None, '', 'None'):
            vdi = self.vdi(image_parent, PARENT_UUID)
            with self.assertRaises(util.SMException):
                vdi._checkCachedParentMatchesImage()
            vdi.sr._linstor.invalidate_volume_image_info.assert_called_once_with(VDI_UUID)

    def test_failed_invalidation_still_cancels(self):
        vdi = self.vdi(OTHER_UUID, PARENT_UUID)
        vdi.sr._linstor.invalidate_volume_image_info.side_effect = Exception('KV unreachable')
        with self.assertRaises(util.SMException):
            vdi._checkCachedParentMatchesImage()

    def test_no_parent_in_both(self):
        for image_parent in (None, '', 'None'):
            vdi = self.vdi(image_parent, None)
            vdi._checkCachedParentMatchesImage()
            vdi.sr._linstor.invalidate_volume_image_info.assert_not_called()

    def test_parent_in_image_only_cancels(self):
        with self.assertRaises(util.SMException):
            self.vdi(PARENT_UUID, None)._checkCachedParentMatchesImage()


class TestParentCheckedBeforeAnyWrite(unittest.TestCase):
    def setUp(self):
        self.sr = new_linstor_sr()
        self.sr.journaler.get.return_value = None
        self.vdi = mock.Mock()
        self.vdi.uuid = VDI_UUID
        self.vdi.parent.uuid = PARENT_UUID
        self.check = self.vdi._checkCachedParentMatchesImage
        self.check.side_effect = util.SMException('stale')

    def test_coalesce(self):
        with mock.patch.object(cleanup.SR, '_create_running_file') as create_running_file:
            with self.assertRaises(util.SMException):
                self.sr._coalesce(self.vdi)
        self.check.assert_called_once_with()
        create_running_file.assert_not_called()
        self.sr.journaler.create.assert_not_called()

    def test_coalesce_already_done_is_not_checked(self):
        # The merge was done before an interruption: only the relink is left.
        self.sr.journaler.get.return_value = '1'
        self.vdi.parent.getAllLeaves.return_value = []
        for name in ('lock', 'unlock', 'scan', 'deleteVDI'):
            setattr(self.sr, name, mock.Mock())
        self.sr._coalesce(self.vdi)
        self.check.assert_not_called()
        self.vdi._relinkSkip.assert_called_once_with()

    def test_leaf_coalesce(self):
        with self.assertRaises(util.SMException):
            self.sr._doCoalesceLeaf(self.vdi, False)
        self.check.assert_called_once_with()
        self.sr.journaler.create.assert_not_called()
        self.vdi.parent._setHidden.assert_not_called()

    def test_relink(self):
        vdi = mock.Mock()
        vdi.sr = self.sr
        vdi.children = [self.vdi]
        with mock.patch('cleanup.IPCFlag') as ipc_flag, mock.patch('cleanup.blktap2') as blktap:
            ipc_flag.return_value.test.return_value = False
            with self.assertRaises(util.SMException):
                cleanup.LinstorVDI._relinkSkip(vdi)
        self.check.assert_called_once_with()
        blktap.VDI.tap_pause.assert_not_called()
        self.vdi._setParent.assert_not_called()


class TestUndoInterruptedCoalesceLeaf(unittest.TestCase):
    def setUp(self):
        self.sr = new_linstor_sr()
        self.sr.vdis = {}
        self.sr._updateSlavesOnUndoLeafCoalesce = mock.Mock()

    def add_vdi(self, uuid):
        vdi = mock.Mock()

        def rename(new_uuid):
            # Everything the undo renames must be invalidated before.
            self.sr._linstor.invalidate_volume_image_info.assert_any_call(vdi.uuid)
            del self.sr.vdis[vdi.uuid]
            vdi.uuid = new_uuid
            self.sr.vdis[new_uuid] = vdi

        vdi.uuid = uuid
        vdi.rename.side_effect = rename
        self.sr.vdis[uuid] = vdi
        return vdi

    def invalidated(self):
        return sorted(c[0][0] for c in self.sr._linstor.invalidate_volume_image_info.call_args_list)

    def test_both_renamed(self):
        tmp_uuid = cleanup.SR.TMP_RENAME_PREFIX + VDI_UUID
        parent = self.add_vdi(VDI_UUID)
        child = self.add_vdi(tmp_uuid)

        self.sr._undoInterruptedCoalesceLeaf(VDI_UUID, PARENT_UUID)

        self.assertEqual(self.invalidated(), sorted([VDI_UUID, tmp_uuid]))
        parent.rename.assert_called_once_with(PARENT_UUID)
        child.rename.assert_called_once_with(VDI_UUID)

    def test_leaf_renamed_only(self):
        tmp_uuid = cleanup.SR.TMP_RENAME_PREFIX + VDI_UUID
        parent = self.add_vdi(PARENT_UUID)
        child = self.add_vdi(tmp_uuid)

        self.sr._undoInterruptedCoalesceLeaf(VDI_UUID, PARENT_UUID)

        self.assertEqual(self.invalidated(), sorted([PARENT_UUID, tmp_uuid]))
        parent.rename.assert_not_called()
        child.rename.assert_called_once_with(VDI_UUID)
