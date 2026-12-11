from sm_typing import override

import unittest
import unittest.mock as mock

from cowutil import CowImageInfo
from linstorcowutil import LinstorCowUtil
from linstorvolumemanager import LinstorVolumeManager
from vditype import VdiType

VDI_UUID = '11111111-1111-1111-1111-111111111111'
PARENT_UUID = '22222222-2222-2222-2222-222222222222'
GRANDPARENT_UUID = '33333333-3333-3333-3333-333333333333'
NEW_UUID = '33333333-3333-3333-3333-333333333333'

HIDDEN = LinstorVolumeManager.PROP_HIDDEN
SIZE_VIRT = LinstorVolumeManager.PROP_SIZE_VIRT
PARENT = LinstorVolumeManager.PROP_PARENT_UUID
INVALID = LinstorVolumeManager.IMAGE_INFO_INVALID


class FakeKV(dict):
    """
    Minimal in-memory replacement of linstor.KV: keys are stored with the
    namespace prefix, like the real implementation.
    """

    def __init__(self):
        super().__init__()
        self._ns = '/'

    def _set_namespace(self, ns):
        ns = ns.strip('/')
        self._ns = '/{}/'.format(ns) if ns else '/'

    # Write-only: the tested code never reads it.
    namespace = property(fset=_set_namespace)

    def get(self, k, d=None):
        return super().get(self._ns + k, d)

    def __setitem__(self, k, v):
        assert isinstance(v, str)
        super().__setitem__(self._ns + k, v)

    def items(self):
        for k, v in list(super().items()):
            if k.startswith(self._ns):
                yield k[len(self._ns):], v

    def pop(self, k):
        return super().pop(self._ns + k)

    def clear(self):
        for k in [k for k in super().keys() if k.startswith(self._ns)]:
            super().pop(k)


def device_path(volume_uuid):
    return LinstorVolumeManager.build_device_path(
        LinstorVolumeManager.PREFIX_VOLUME + volume_uuid
    )


def make_manager(volume_uuids):
    manager = object.__new__(LinstorVolumeManager)
    manager._kv_cache = FakeKV()
    manager._kv_cache_dirty = False
    manager._volumes = set()
    manager._logger = mock.Mock()

    for volume_uuid in volume_uuids:
        properties = manager._get_volume_properties(volume_uuid)
        properties[LinstorVolumeManager.PROP_NOT_EXISTS] = LinstorVolumeManager.STATE_EXISTS
        properties[LinstorVolumeManager.PROP_VOLUME_NAME] = LinstorVolumeManager.PREFIX_VOLUME + volume_uuid
        manager._volumes.add(volume_uuid)

    return manager


def get_prop(manager, volume_uuid, prop):
    return manager._get_volume_properties(volume_uuid).get(prop)


class TestLinstorVolumeManagerImageInfo(unittest.TestCase):
    @override
    def setUp(self):
        self.manager = make_manager([VDI_UUID, PARENT_UUID])

    def test_get_missing(self):
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_set_then_get(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024, parent_uuid=PARENT_UUID)

        self.assertEqual(get_prop(self.manager, VDI_UUID, HIDDEN), '1')
        self.assertEqual(get_prop(self.manager, VDI_UUID, SIZE_VIRT), '1024')
        self.assertEqual(
            self.manager.get_volume_image_info(VDI_UUID, complete_only=True),
            {'hidden': True, 'size_virt': 1024, 'parent_uuid': PARENT_UUID}
        )

    def test_set_without_parent(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=False, size_virt=1024, parent_uuid='')

        self.assertEqual(
            self.manager.get_volume_image_info(VDI_UUID, complete_only=True),
            {'hidden': False, 'size_virt': 1024, 'parent_uuid': ''}
        )

    def test_set_partial(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True)

        self.assertEqual(get_prop(self.manager, VDI_UUID, HIDDEN), '1')
        self.assertIsNone(get_prop(self.manager, VDI_UUID, SIZE_VIRT))
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_invalidate_one(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024, parent_uuid='')
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False)

        self.assertEqual(get_prop(self.manager, VDI_UUID, HIDDEN), '1')
        self.assertEqual(get_prop(self.manager, VDI_UUID, SIZE_VIRT), INVALID)
        self.assertEqual(get_prop(self.manager, VDI_UUID, PARENT), '')
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))
        self.assertEqual(
            self.manager.get_volume_image_info(VDI_UUID),
            {'hidden': True, 'parent_uuid': ''}
        )

    def test_fields(self):
        self.assertEqual(self.manager.get_volume_image_info(VDI_UUID), {})
        self.manager.set_volume_image_info(VDI_UUID, size_virt=1024)
        self.assertEqual(self.manager.get_volume_image_info(VDI_UUID), {'size_virt': 1024})
        self.manager.set_volume_image_info(VDI_UUID, hidden=False, parent_uuid=PARENT_UUID)
        self.assertEqual(
            self.manager.get_volume_image_info(VDI_UUID),
            {'hidden': False, 'size_virt': 1024, 'parent_uuid': PARENT_UUID}
        )

    def test_invalidate_all(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024, parent_uuid=PARENT_UUID)
        self.manager.invalidate_volume_image_info(VDI_UUID)

        for prop in LinstorVolumeManager.IMAGE_INFO_PROPS:
            self.assertEqual(get_prop(self.manager, VDI_UUID, prop), INVALID)
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_invalid_parent(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024)
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, size_virt=False)

        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_bad_values(self):
        for hidden, size_virt in (('2', '1024'), ('1', 'abc'), ('1', '-1'), ('1', '')):
            properties = self.manager._get_volume_properties(VDI_UUID)
            properties[HIDDEN] = hidden
            properties[SIZE_VIRT] = size_virt
            properties[PARENT] = ''
            self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True), (hidden, size_virt))

    def test_update_volume_uuid_moves_image_info(self):
        self.manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024, parent_uuid=PARENT_UUID)

        self.manager.update_volume_uuid(VDI_UUID, NEW_UUID)

        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))
        self.assertEqual(
            self.manager.get_volume_image_info(NEW_UUID, complete_only=True),
            {'hidden': True, 'size_virt': 1024, 'parent_uuid': PARENT_UUID}
        )

    def test_update_volume_uuid_without_image_info(self):
        self.manager.update_volume_uuid(VDI_UUID, NEW_UUID)

        for prop in LinstorVolumeManager.IMAGE_INFO_PROPS:
            self.assertEqual(get_prop(self.manager, NEW_UUID, prop), INVALID)
        self.assertIsNone(self.manager.get_volume_image_info(NEW_UUID, complete_only=True))

    def test_build_volumes_invalidates_undestroyable_volume(self):
        manager = make_manager([])
        volume_name = LinstorVolumeManager.PREFIX_VOLUME + VDI_UUID
        properties = manager._get_volume_properties(VDI_UUID)
        properties[LinstorVolumeManager.PROP_NOT_EXISTS] = LinstorVolumeManager.STATE_CREATING
        properties[LinstorVolumeManager.PROP_VOLUME_NAME] = volume_name
        manager.set_volume_image_info(VDI_UUID, hidden=True, size_virt=1024, parent_uuid=PARENT_UUID)

        with mock.patch.object(LinstorVolumeManager, '_fetch_resource_names', return_value={volume_name}), \
                mock.patch.object(LinstorVolumeManager, '_destroy_resource', side_effect=Exception('in use')):
            manager._build_volumes(repair=True)

        deleted_uuid = 'DELETED_0_' + VDI_UUID
        for prop in LinstorVolumeManager.IMAGE_INFO_PROPS:
            self.assertEqual(get_prop(manager, deleted_uuid, prop), INVALID)
        self.assertIsNone(get_prop(manager, VDI_UUID, LinstorVolumeManager.PROP_VOLUME_NAME))


class TestLinstorCowUtilImageInfo(unittest.TestCase):
    @override
    def setUp(self):
        self.manager = make_manager([VDI_UUID, PARENT_UUID])
        # The image itself is never accessed: all cowutil calls are mocked.
        with mock.patch('linstorcowutil.getCowUtil', return_value=mock.MagicMock()):
            self.linstorcowutil = LinstorCowUtil(None, self.manager, VdiType.VHD)
        self.cowutil = self.linstorcowutil.cowutil
        self.path = device_path(VDI_UUID)
        self.parent_path = device_path(PARENT_UUID)

        log_patcher = mock.patch('linstorcowutil.util.SMlog', autospec=True)
        self.mock_log = log_patcher.start()
        self.addCleanup(log_patcher.stop)

    def store(self, hidden=False, size_virt=1024, parent_uuid=PARENT_UUID):
        self.manager.set_volume_image_info(VDI_UUID, hidden=hidden, size_virt=size_virt, parent_uuid=parent_uuid)

    def image_info(self, size_virt=4096, hidden=True, parent=True):
        info = CowImageInfo(VDI_UUID)
        info.path = self.path
        info.sizeVirt = size_virt
        info.sizePhys = 8192
        info.hidden = hidden
        if parent:
            info.parentUuid = PARENT_UUID
            info.parentPath = self.parent_path
        return info

    def assert_image_info(self, hidden, size_virt, parent_uuid):
        self.assertEqual(
            self.manager.get_volume_image_info(VDI_UUID, complete_only=True),
            {'hidden': hidden, 'size_virt': size_virt, 'parent_uuid': parent_uuid}
        )

    def assert_all_invalid(self):
        for prop in LinstorVolumeManager.IMAGE_INFO_PROPS:
            self.assertEqual(get_prop(self.manager, VDI_UUID, prop), INVALID)

    # --------------------------------------------------------------------------
    # get_info.
    # --------------------------------------------------------------------------

    def test_get_info_hit(self):
        self.store(hidden=True)

        with mock.patch.object(self.cowutil, 'getInfo') as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID)

        get_info.assert_not_called()
        self.assertEqual(info.uuid, VDI_UUID)
        self.assertEqual(info.path, self.path)
        self.assertEqual(info.sizeVirt, 1024)
        self.assertEqual(info.sizePhys, -1)
        self.assertEqual(info.sizeAllocated, -1)
        self.assertTrue(info.hidden)
        self.assertEqual(info.parentUuid, PARENT_UUID)
        self.assertEqual(info.parentPath, self.parent_path)

    def test_get_info_hit_no_parent(self):
        self.store(parent_uuid='')

        with mock.patch.object(self.cowutil, 'getInfo') as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID)

        get_info.assert_not_called()
        self.assertEqual(info.parentUuid, '')
        self.assertEqual(info.parentPath, '')

    def test_get_info_hit_without_include_parent(self):
        self.store()

        with mock.patch.object(self.cowutil, 'getInfo') as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID, include_parent=False)

        get_info.assert_not_called()
        self.assertEqual(info.parentUuid, '')

    def test_get_info_miss_stores_info(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()) as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID, store_info=True)

        get_info.assert_called_once()
        self.assertEqual(info.sizePhys, 8192)
        self.assert_image_info(True, 4096, PARENT_UUID)

    def test_get_info_miss_no_parent(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(parent=False)):
            self.linstorcowutil.get_info(VDI_UUID, store_info=True)

        self.assert_image_info(True, 4096, '')

    def test_get_info_invalid_reads_image(self):
        self.store()
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False)

        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()) as get_info:
            self.linstorcowutil.get_info(VDI_UUID, store_info=True)

        get_info.assert_called_once()
        self.assert_image_info(True, 4096, PARENT_UUID)

    def test_get_info_miss_without_store_info_not_stored(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()) as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID)

        get_info.assert_called_once()
        self.assertEqual(info.sizeVirt, 4096)
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def stale_logs(self):
        # `call.args` / `call.kwargs` don't exist before Python 3.8: unpack.
        return [
            args[0] for args, _ in self.mock_log.call_args_list
            if args[0].startswith('Stale image info')
        ]

    def test_get_info_hit_stale_parent_reads_image(self):
        # Only the parent is stale: it no longer exists.
        self.store(hidden=True, size_virt=4096, parent_uuid=NEW_UUID)

        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()) as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID)

        get_info.assert_called_once()
        self.assertEqual(info.parentUuid, PARENT_UUID)
        self.assertEqual(self.mock_log.call_count, 2)
        stale = self.stale_logs()
        self.assertEqual(len(stale), 1)
        self.assertIn('parent_uuid', stale[0])

    def test_get_info_partial_miss_matching_fields(self):
        self.store(hidden=True, size_virt=1024)
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False)

        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()) as get_info:
            info = self.linstorcowutil.get_info(VDI_UUID)

        get_info.assert_called_once()
        self.assertEqual(info.sizeVirt, 4096)  # The invalid field isn't compared.
        self.assertEqual(self.stale_logs(), [])

    def test_get_info_partial_miss_stale_field_is_logged(self):
        self.store(hidden=False, size_virt=4096)
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False, size_virt=True)

        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(hidden=True)):
            info = self.linstorcowutil.get_info(VDI_UUID)

        self.assertTrue(info.hidden)  # The image value is used.
        stale = self.stale_logs()
        self.assertEqual(len(stale), 1)
        self.assertIn('hidden is False in the cache, True in the image', stale[0])

    def test_get_info_without_parent_doesnt_compare_parent(self):
        self.store(hidden=True, parent_uuid=NEW_UUID)
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False)

        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(parent=False)):
            self.linstorcowutil.get_info(VDI_UUID, include_parent=False)

        self.assertEqual(self.stale_logs(), [])

    def test_get_info_nothing_cached_nothing_compared(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()):
            self.linstorcowutil.get_info(VDI_UUID)

        self.assertEqual(self.stale_logs(), [])

    def test_get_info_scan_error_not_compared(self):
        self.store(hidden=False)
        self.manager.invalidate_volume_image_info(VDI_UUID, hidden=False, parent_uuid=False)
        info = self.image_info(hidden=True)
        info.error = 'scan-error=1'

        with mock.patch.object(self.cowutil, 'getInfo', return_value=info):
            self.linstorcowutil.get_info(VDI_UUID)

        self.assertEqual(self.stale_logs(), [])

    def test_get_info_miss_without_include_parent_not_stored(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(parent=False)):
            self.linstorcowutil.get_info(VDI_UUID, include_parent=False, store_info=True)

        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_get_info_store_failure_is_not_fatal(self):
        with mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info()), \
                mock.patch.object(LinstorVolumeManager, 'set_volume_image_info', side_effect=Exception('KV down')):
            info = self.linstorcowutil.get_info(VDI_UUID, store_info=True)

        self.assertEqual(info.sizeVirt, 4096)
        self.mock_log.assert_called_once()

    def test_get_info_read_failure(self):
        with mock.patch.object(self.cowutil, 'getInfo', side_effect=Exception('read error')):
            with self.assertRaises(Exception):
                self.linstorcowutil.get_info(VDI_UUID)

        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    # --------------------------------------------------------------------------
    # Setters.
    # --------------------------------------------------------------------------

    def check_invalid_during_call(self, props):
        def side_effect(*args, **kwargs):
            for prop in props:
                self.assertEqual(get_prop(self.manager, VDI_UUID, prop), INVALID)
            return 0
        return side_effect

    def test_set_hidden(self):
        self.store(hidden=False)

        with mock.patch.object(self.cowutil, 'setHidden', side_effect=self.check_invalid_during_call([HIDDEN])) as set_hidden:
            self.linstorcowutil.set_hidden(self.path, True)

        set_hidden.assert_called_once_with(self.path, True)
        self.assert_image_info(True, 1024, PARENT_UUID)

    def test_set_hidden_failure_stays_invalid(self):
        self.store(hidden=False)

        with mock.patch.object(self.cowutil, 'setHidden', side_effect=Exception('write error')):
            with self.assertRaises(Exception):
                self.linstorcowutil.set_hidden(self.path, True)

        self.assertEqual(get_prop(self.manager, VDI_UUID, HIDDEN), INVALID)
        self.assertEqual(get_prop(self.manager, VDI_UUID, SIZE_VIRT), '1024')
        self.assertIsNone(self.manager.get_volume_image_info(VDI_UUID, complete_only=True))

    def test_set_hidden_kv_write_failure_is_not_fatal(self):
        self.store(hidden=False)

        with mock.patch.object(self.cowutil, 'setHidden'), \
                mock.patch.object(LinstorVolumeManager, 'set_volume_image_info', side_effect=Exception('KV down')):
            self.linstorcowutil.set_hidden(self.path, True)

        self.assertEqual(get_prop(self.manager, VDI_UUID, HIDDEN), INVALID)
        self.mock_log.assert_called_once()

    def test_set_parent(self):
        self.store(parent_uuid='')

        with mock.patch.object(self.cowutil, 'setParent', side_effect=self.check_invalid_during_call([PARENT])):
            self.linstorcowutil.set_parent(self.path, self.parent_path, False)

        self.assert_image_info(False, 1024, PARENT_UUID)

    def test_force_parent(self):
        self.store(parent_uuid='')

        with mock.patch.object(self.cowutil, 'setParent', side_effect=self.check_invalid_during_call([PARENT])):
            self.linstorcowutil.force_parent(self.path, self.parent_path)

        self.assert_image_info(False, 1024, PARENT_UUID)

    def test_set_size_virt(self):
        self.store()

        with mock.patch.object(self.cowutil, 'setSizeVirt', side_effect=self.check_invalid_during_call([SIZE_VIRT])):
            self.linstorcowutil.set_size_virt(self.path, 4096, 'journal')

        self.assert_image_info(False, 4096, PARENT_UUID)

    def test_set_size_virt_failure_stays_invalid(self):
        self.store()

        with mock.patch.object(self.cowutil, 'setSizeVirt', side_effect=Exception('resize error')), \
                mock.patch.object(self.linstorcowutil, '_get_hosts', side_effect=Exception('no remote')):
            with self.assertRaises(Exception):
                self.linstorcowutil.set_size_virt(self.path, 4096, 'journal')

        self.assertEqual(get_prop(self.manager, VDI_UUID, SIZE_VIRT), INVALID)

    def test_set_size_virt_fast(self):
        self.store()

        with mock.patch.object(self.cowutil, 'setSizeVirtFast', side_effect=self.check_invalid_during_call([SIZE_VIRT])):
            self.linstorcowutil.set_size_virt_fast(self.path, 4096)

        self.assert_image_info(False, 4096, PARENT_UUID)

    def test_unchanged_by_modifiers(self):
        cases = (
            ('kill_data', 'killData'),
            ('force_coalesce', 'coalesce')
        )
        for method, cowutil_method in cases:
            self.store()
            with mock.patch.object(self.cowutil, cowutil_method, return_value=0), \
                    mock.patch.object(LinstorVolumeManager, 'invalidate_volume_image_info') as invalidate, \
                    mock.patch.object(LinstorVolumeManager, 'set_volume_image_info') as set_info:
                getattr(self.linstorcowutil, method)(self.path)

            invalidate.assert_not_called()
            set_info.assert_not_called()
            self.assert_image_info(False, 1024, PARENT_UUID)

    def test_snapshot(self):
        self.store()

        with mock.patch.object(self.cowutil, 'snapshot', side_effect=self.check_invalid_during_call(
            LinstorVolumeManager.IMAGE_INFO_PROPS
        )), mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(hidden=False)) as get_info:
            self.linstorcowutil.snapshot(self.path, self.parent_path, False)

        get_info.assert_called_once_with(self.path, self.linstorcowutil._extract_uuid)
        self.assert_image_info(False, 4096, PARENT_UUID)

    def test_snapshot_empty_parent_skipped(self):
        # The parent is empty: the image is linked to the grandparent.
        image_info = self.image_info(hidden=False)
        image_info.parentUuid = GRANDPARENT_UUID

        with mock.patch.object(self.cowutil, 'snapshot'), \
                mock.patch.object(self.cowutil, 'getInfo', return_value=image_info):
            self.linstorcowutil.snapshot(self.path, self.parent_path, False)

        self.assert_image_info(False, 4096, GRANDPARENT_UUID)

    def test_snapshot_without_parent(self):
        with mock.patch.object(self.cowutil, 'snapshot'), \
                mock.patch.object(self.cowutil, 'getInfo', return_value=self.image_info(hidden=False, parent=False)):
            self.linstorcowutil.snapshot(self.path, self.parent_path, False)

        self.assert_image_info(False, 4096, '')

    def test_snapshot_read_failure_is_not_fatal(self):
        self.store()

        with mock.patch.object(self.cowutil, 'snapshot'), \
                mock.patch.object(self.cowutil, 'getInfo', side_effect=Exception('read error')), \
                mock.patch('linstorcowutil.util.retry', side_effect=lambda f, *a, **k: f()):
            self.linstorcowutil.snapshot(self.path, self.parent_path, False)

        self.assert_all_invalid()
        self.assertIn('Failed to read the image info', self.mock_log.call_args[0][0])

    def test_snapshot_failure_not_stored(self):
        self.store()

        with mock.patch.object(self.cowutil, 'snapshot', side_effect=Exception('snapshot error')), \
                mock.patch.object(self.cowutil, 'getInfo') as get_info:
            with self.assertRaises(Exception):
                self.linstorcowutil.snapshot(self.path, self.parent_path, False)

        get_info.assert_not_called()
        self.assert_all_invalid()

    def test_force_repair(self):
        self.store()

        with mock.patch.object(self.cowutil, 'repair', side_effect=self.check_invalid_during_call(
            LinstorVolumeManager.IMAGE_INFO_PROPS
        )) as repair:
            self.linstorcowutil.force_repair(self.path)

        repair.assert_called_once()
        self.assert_all_invalid()

    def test_create(self):
        with mock.patch.object(self.cowutil, 'create', side_effect=self.check_invalid_during_call(
            LinstorVolumeManager.IMAGE_INFO_PROPS
        )):
            self.linstorcowutil.create(self.path, 2048, False)

        self.assert_image_info(False, 2048, '')

    def test_create_failure_not_stored(self):
        with mock.patch.object(self.cowutil, 'create', side_effect=Exception('create error')):
            with self.assertRaises(Exception):
                self.linstorcowutil.create(self.path, 1024, False)

        self.assert_all_invalid()

    def test_unrelated_setter_keeps_info(self):
        self.store()

        with mock.patch.object(self.cowutil, 'setKey'):
            self.linstorcowutil.set_key(self.path, 'key')

        self.assert_image_info(False, 1024, PARENT_UUID)
