import unittest
from unittest import mock

import LinstorSR
from srmetadata import VDI_TYPE_TAG
from vditype import VdiType

VDI_UUID = '11111111-1111-1111-1111-111111111111'
BASE_UUID = '22222222-2222-2222-2222-222222222222'


class TestUndoClone(unittest.TestCase):
    def setUp(self):
        # Children of one mock, to check the call order across both. Not
        # `attach_mock`: before Python 3.8 it ignores mocks with a parent.
        self.calls = mock.Mock()

        # The constructor needs XAPI and LINSTOR: only set what `_undo_clone`
        # uses.
        self.sr = object.__new__(LinstorSR.LinstorSR)
        self.sr.session = mock.Mock()
        self.sr.vdis = {}
        self.sr.vdi = mock.Mock()
        self.sr._get_journaler = mock.Mock()
        self.sr._linstor = self.calls.linstor
        self.sr._linstor.get_volume_metadata.return_value = {VDI_TYPE_TAG: VdiType.VHD}
        self.calls.cowutil.get_info.return_value.hidden = True

        for patcher in (
            mock.patch('LinstorSR.LinstorCowUtil', return_value=self.calls.cowutil),
            mock.patch('LinstorSR.util.pathexists', return_value=True),
            mock.patch('LinstorSR.util.SMlog')
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def undo_clone(self):
        volume_names = {VDI_UUID: 'xcp-volume-vdi', BASE_UUID: 'xcp-volume-base'}
        self.sr._undo_clone(volume_names, VDI_UUID, BASE_UUID, None)

    def index(self, expected_call):
        return self.calls.mock_calls.index(expected_call)

    def test_base_invalidated_before_reading_hidden(self):
        self.undo_clone()

        self.sr._linstor.invalidate_volume_image_info.assert_called_once_with(BASE_UUID)
        invalidate = self.index(mock.call.linstor.invalidate_volume_image_info(BASE_UUID))
        self.assertLess(invalidate, self.index(mock.call.cowutil.get_info(BASE_UUID, False)))
        self.assertLess(invalidate, self.index(mock.call.linstor.update_volume_uuid(BASE_UUID, VDI_UUID)))

    def test_undestroyable_vdi_invalidated_before_deleted_rename(self):
        self.sr._linstor.destroy_volume.side_effect = Exception('in use')

        self.undo_clone()

        invalidate = self.index(mock.call.linstor.invalidate_volume_image_info(VDI_UUID))
        rename = self.index(mock.call.linstor.update_volume_uuid(VDI_UUID, 'DELETED_' + VDI_UUID, force=True))
        self.assertLess(invalidate, rename)
