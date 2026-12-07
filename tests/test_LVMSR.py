from sm_typing import override

import copy
import os
import unittest
import unittest.mock as mock

import uuid

import cleanup
import cowutil
import lvmcowutil
import LVMSR
import lvutil
import vhdutil

from vditype import VdiType

import testlib
import util
import xs_errors

PV_FOR_VG_DATA = "/dev/mapper/3600a098038314650465d523777417142"


class SMLog(object):
    def __call__(self, *args):
        print(args)


class Stubs(object):
    def init_stubs(self):
        self._stubs = []

    def stubout(self, *args, **kwargs):
        patcher = mock.patch( * args, ** kwargs)
        self._stubs.append(patcher)
        return patcher.start()

    def remove_stubs(self):
        for patcher in self._stubs:
            patcher.stop()


class TestLVMSR(unittest.TestCase, Stubs):
    @override
    def setUp(self) -> None:
        self.init_stubs()

    @override
    def tearDown(self) -> None:
        self.remove_stubs()

    def create_LVMSR(self, master=False, command='foo', sr_uuid=None, extra_params={}):
        srcmd = mock.Mock()
        srcmd.dconf = {'device': '/dev/bar'}
        if master:
            srcmd.dconf.update({"SRmaster": "true"})
        srcmd.params = {
            'command': command,
            'session_ref': 'some session ref',
            'sr_ref': 'test_sr_ref'}
        srcmd.params.update(extra_params)
        if sr_uuid is None:
            sr_uuid = str(uuid.uuid4())

        self.stubout('SR.SR.is_shared', return_value=False)
        self.stubout('LVMSR.util.is_master', return_value=master)

        return LVMSR.LVMSR(srcmd, sr_uuid)

    @mock.patch('lvutil.Fairlock', autospec=True)
    @mock.patch('lvmcowutil.LvmCowUtil.getVDIInfo')
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_loadvids(self, mock_xenapi, mock_lock, mock_getVDIInfo, mock_lvlock):
        """sr.allVDIs populated by _loadvdis"""

        vdi_uuid = 'some VDI UUID'
        vdi_info = lvmcowutil.VDIInfo(vdi_uuid)
        vdi_info.vdiType = VdiType.VHD
        mock_getVDIInfo.return_value = {vdi_uuid: vdi_info}
        sr = self.create_LVMSR()

        sr._loadvdis()

        self.assertEqual([vdi_uuid], list(sr.allVDIs.keys()))

    @mock.patch('lvmcowutil.LvmCowUtil.refreshVolumeOnAllSlaves')
    @mock.patch('lvmcowutil.LvmCowUtil.getVDIInfo')
    @mock.patch('journaler.Journaler.getAll', autospec=True)
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_undoAllInflateJournals(
            self,
            mock_xenapi,
            mock_lock,
            mock_getAll,
            mock_getVDIInfo,
            mock_lvmcowutil_refreshVolumeOnAllSlaves):
        """No LV refresh on slaves when Cleaning up local COW image SR's journal"""

        self.stubout('journaler.Journaler.remove')
        self.stubout('util.zeroOut')
        self.stubout('lvmcowutil.LvmCowUtil.deflate')
        self.stubout('util.SMlog', new_callable=SMLog)
        self.stubout('lvmcache.LVMCache')

        vdi_uuid = 'some VDI UUID'
        vdi_info = lvmcowutil.VDIInfo(vdi_uuid)
        vdi_info.vdiType = VdiType.VHD
        mock_getAll.return_value = {vdi_uuid: '0'}
        mock_getVDIInfo.return_value = {vdi_uuid: vdi_info}

        sr = self.create_LVMSR()

        sr._undoAllInflateJournals()
        self.assertEqual(0, mock_lvmcowutil_refreshVolumeOnAllSlaves.call_count)

    @mock.patch('LVMSR.cleanup', autospec=True)
    @mock.patch('LVMSR.IPCFlag', autospec=True)
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    @testlib.with_context
    def test_srlifecycle_success(self,
                            context,
                            mock_xenapi,
                            mock_lock,
                            mock_ipc,
                            mock_cleanup):
        sr_uuid = str(uuid.uuid4())
        self.stubout('lvutil._checkVG')
        mock_lvm_cache = self.stubout('lvmcache.LVMCache')
        mock_get_vg_stats = self.stubout('lvutil._getVGstats')
        mock_scsi_get_size = self.stubout('scsiutil.getsize')

        device_size = 100 * 1024 * 1024
        device_free = 10 * 1024 * 1024
        mock_get_vg_stats.return_value = {
            'physical_size': device_size,
            'physical_utilisation': device_free}
        mock_scsi_get_size.return_value = device_size
        mock_lvm_cache.return_value.checkLV.return_value = False

        mock_session = mock_xenapi.xapi_local.return_value
        mock_session.xenapi.SR.get_sm_config.return_value = {
            'allocation': 'thick',
            'use_vhd': 'true'
        }
        vdi_data = {
            'vdi1_ref': {
                'uuid': str(uuid.uuid4()),
                'name_label': "VDI1",
                'name_description': "First VDI",
                'is_a_snapshot': False,
                'snapshot_of': None,
                'snapshot_time': None,
                'type': 'User',
                'metadata-of-pool': None,
                'sm-config': {
                    'vdi_type': 'vhd'
                }
            },
            'vdi2_ref': {
                'uuid': str(uuid.uuid4()),
                'name_label': "VDI2",
                'name_description': "Second VDI",
                'is_a_snapshot': False,
                'snapshot_of': None,
                'snapshot_time': None,
                'type': 'User',
                'metadata-of-pool': None,
                'sm-config': {
                    'vdi_type': 'vhd'
                }
            }
        }
        mock_session.xenapi.SR.get_VDIs.return_value = list(vdi_data.keys())

        def get_vdi_data(vdi_key, vdi_ref):
            return vdi_data[vdi_ref][vdi_key]

        def get_vdi_by_uuid(vdi_uuid):
            return [v for v in vdi_data if v['uuid'] == vdi_uuid][0]

        mock_session.xenapi.VDI.get_uuid.side_effect = (
            lambda x: get_vdi_data('uuid', x))
        mock_session.xenapi.VDI.get_name_label.side_effect = (
            lambda x: get_vdi_data('name_label', x))
        mock_session.xenapi.VDI.get_name_description.side_effect = (
            lambda x: get_vdi_data('name_description', x))
        mock_session.xenapi.VDI.get_is_a_snapshot.side_effect = (
            lambda x: get_vdi_data('is_a_snapshot', x))
        mock_session.xenapi.VDI.get_snapshot_time.side_effect = (
            lambda x: get_vdi_data('snapshot_time', x))
        mock_session.xenapi.VDI.get_type.side_effect = (
            lambda x: get_vdi_data('type', x))
        mock_session.xenapi.VDI.get_metadata_of_pool.side_effect = (
            lambda x: get_vdi_data('metadata-of-pool', x))
        mock_session.xenapi.VDI.get_sm_config.side_effect = (
            lambda x: get_vdi_data('sm-config', x))
        mock_session.xenapi.VDI.get_by_uuid.side_effect = get_vdi_by_uuid

        sr = self.create_LVMSR(master=True, command='sr_attach',
                                sr_uuid=sr_uuid)
        os.makedirs(sr.path)

        # Act (1)
        # This introduces the metadata volume
        sr.attach(sr.uuid)

        # Arrange (2)
        sr = self.create_LVMSR(master=True, command='sr_detach',
                                sr_uuid=sr_uuid)

        # Arrange for detach
        self.stubout('LVMSR.Fairlock')
        mock_remove_device = self.stubout(
            'LVMSR.lvutil.removeDevMapperEntry')
        mock_glob = self.stubout('glob.glob')
        mock_vdi_uuid = "72101dbd-bd62-4a14-a03c-afca8cceec86"
        mock_filepath = os.path.join(
            '/dev/mapper/', 'VG_XenStorage'
            f'--{sr_uuid.replace("-", "--")}-'
            f'{mock_vdi_uuid.replace("-", "--")}')
        mock_glob.return_value = [mock_filepath]
        mock_open_handles = self.stubout(
            'LVMSR.util.doesFileHaveOpenHandles')

        # Act (Detach)
        with self.assertRaises(Exception):
            # Fail the first one with busy handles
            mock_open_handles.return_value = True
            sr.detach(sr.uuid)

        # Now succeed
        mock_open_handles.return_value = False
        sr.detach(sr.uuid)

        # Assert for detach
        mock_remove_device.assert_called_once_with(mock_filepath, False)

        # Create new SR
        mock_lvm_cache.return_value.checkLV.return_value = True
        sr = self.create_LVMSR(master=True, command='sr_attach',
                                sr_uuid=sr_uuid)

        # Act (2)
        # This syncs the already existing metadata volume
        print("Doing second attach")
        sr.attach(sr.uuid)

        # Now resize
        mock_cmd_lvm = self.stubout('lvutil.cmd_lvm')
        lvm_cmds = {
            "pvs": PV_FOR_VG_DATA,
            "pvresize": ""
        }
        def cmd(args):
            return lvm_cmds[args[0]]

        mock_cmd_lvm.side_effect = cmd
        mock_scsi_get_size.return_value = device_size + (2 * 1024 * 1024 * 1024)
        sr.scan(sr.uuid)

        # Find new VDI during scan
        extended_vdi_data = copy.deepcopy(vdi_data)
        extended_vdi_data.update({
            'vdi3_ref': {
                'uuid': str(uuid.uuid4()),
                'name_label': "VDI3",
                'name_description': "Third  VDI",
                'is_a_snapshot': False,
                'snapshot_of': None,
                'snapshot_time': None,
                'type': 'User',
                'metadata-of-pool': None,
                'sm-config': {
                    'vdi_type': 'vhd'
                }
            }})
        with mock.patch('LVMSR.LVMMetadataHandler', autospec=True) as m, \
             mock.patch('vhdutil.VhdUtil', autospec=True) as v:
            m.return_value.getMetadata.return_value = [
                None, self.convert_vdi_to_meta(extended_vdi_data)]
            v.return_value.getParentNoCheck.return_value = None
            v.return_value.getDefaultPreallocationSizeVirt.return_value = vhdutil.VHD_MAX_VOLUME_SIZE
            sr.scan(sr.uuid)

            lvm_cache = mock_lvm_cache.return_value
            self.assertEqual(1, lvm_cache.activate.call_count)
            self.assertEqual(1, lvm_cache.deactivate.call_count)

        # Act (3)
        # This tests SR metadata updates
        sr.updateSRMetadata('thick')

        # Test that removing vdi_type on a vdi does crash properly
        del vdi_data['vdi2_ref']['sm-config']['vdi_type']
        with self.assertRaises(Exception):
            # Fail on vdi2_ref
            sr.updateSRMetadata('thick')

    def convert_vdi_to_meta(self, vdi_data):
        metadata = {}
        for item in vdi_data.items():
            metadata[item[0]] = {
                'uuid': item[1]['uuid'],
                'is_a_snapshot': item[1]['is_a_snapshot'],
                'snapshot_of': item[1]['snapshot_of'],
                'vdi_type': item[1]['sm-config']['vdi_type'],
                'name_label': item[1]['name_label'],
                'name_description': item[1]['name_description'],
                'type': item[1]['type'],
                'read_only': False,
                'managed': True,
            }
        return metadata

    @mock.patch('LVMSR.cleanup', autospec=True)
    @mock.patch('LVMSR.IPCFlag', autospec=True)
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('LVMSR.LvmCowUtil.getVolumeInfo')
    @mock.patch('LVMSR.LvmCowUtil.getVDIInfo')
    @mock.patch('LVMSR.SR.XenAPI')
    @testlib.with_context
    def test_snapshotof_success(self,
                            context,
                            mock_xenapi,
                            mock_getVDIInfo,
                            mock_getVolumeInfo,
                            mock_lock,
                            mock_ipc,
                            mock_cleanup):
        sr_uuid = str(uuid.uuid4())
        self.stubout('LVMSR.lvutil._checkVG')
        mock_lvm_cache = self.stubout('LVMSR.lvmcache.LVMCache')
        mock_get_vg_stats = self.stubout('LVMSR.lvutil._getVGstats')
        mock_scsi_get_size = self.stubout('LVMSR.scsiutil.getsize')
        mock_getAllInfoFromVG = self.stubout('vhdutil.VhdUtil.getAllInfoFromVG')
        mock_sr_util_pathexists = self.stubout('LVMSR.util.pathexists')
        mock_sr_util_gen_uuid = self.stubout('LVMSR.util.gen_uuid')
        mock_cleanup.SR.TMP_RENAME_PREFIX = cleanup.SR.TMP_RENAME_PREFIX

        device_size = 100 * 1024 * 1024
        device_free = 10 * 1024 * 1024
        mock_get_vg_stats.return_value = {
            'physical_size': device_size,
            'physical_utilisation': device_free,
            'freespace': device_size - device_free}
        mock_scsi_get_size.return_value = device_size
        mock_lvm_cache.return_value.checkLV.return_value = False
        mock_lvm_cache.return_value.getSize.return_value = 10240

        mock_session = mock_xenapi.xapi_local.return_value
        mock_session.xenapi.SR.get_sm_config.return_value = {
            'allocation': 'thick',
            'use_vhd': 'true'
        }
        vdi_data = {
            'vdi1_ref': {
                'uuid': str(uuid.uuid4()),
                'name_label': "VDI1",
                'name_description': "First VDI",
                'is_a_snapshot': False,
                'snapshot_of': None,
                'snapshot_time': None,
                'type': 'User',
                'metadata-of-pool': None,
                'sm-config': {
                    'vdi_type': 'vhd'
                }
            }
        }
        metadata = {}

        def get_vdis(sr_ref):
            return list(vdi_data.keys())

        def get_vdi_data(vdi_key, vdi_ref):
            return vdi_data[vdi_ref][vdi_key]

        def get_vdi_by_uuid(vdi_uuid):
            return [v for v in vdi_data if vdi_data[v]['uuid'] == vdi_uuid][0]

        def db_introduce(uuid, label, description, sr_ref, ty, shareable, read_only, other_config, location, xenstore_data, sm_config, managed, size, utilisation, metadata_of_pool, is_a_snapshot, snapshot_time, snapshot_of, cbt_enabled):
            vdi_data.update({
                'vdi3_ref': {
                    'uuid': uuid,
                    'name_label': label,
                    'name_description': description,
                    'is_a_snapshot': is_a_snapshot,
                    'snapshot_of': snapshot_of,
                    'snapshot_time': snapshot_time,
                    'type': ty,
                    'metadata-of-pool': metadata_of_pool,
                    'sm-config': {
                        'vdi_type': 'vhd'
                    }
                }})
            return 'vdi3_ref'

        mock_session.xenapi.VDI.get_uuid.side_effect = (
            lambda x: get_vdi_data('uuid', x))
        mock_session.xenapi.VDI.get_name_label.side_effect = (
            lambda x: get_vdi_data('name_label', x))
        mock_session.xenapi.VDI.get_name_description.side_effect = (
            lambda x: get_vdi_data('name_description', x))
        mock_session.xenapi.VDI.get_is_a_snapshot.side_effect = (
            lambda x: get_vdi_data('is_a_snapshot', x))
        mock_session.xenapi.VDI.get_snapshot_of.side_effect = (
            lambda x: get_vdi_data('snapshot_of', x))
        mock_session.xenapi.VDI.get_snapshot_time.side_effect = (
            lambda x: get_vdi_data('snapshot_time', x))
        mock_session.xenapi.VDI.get_type.side_effect = (
            lambda x: get_vdi_data('type', x))
        mock_session.xenapi.VDI.get_metadata_of_pool.side_effect = (
            lambda x: get_vdi_data('metadata-of-pool', x))
        mock_session.xenapi.VDI.get_sm_config.side_effect = (
            lambda x: get_vdi_data('sm-config', x))
        mock_session.xenapi.SR.get_VDIs.side_effect = get_vdis
        mock_session.xenapi.VDI.get_by_uuid.side_effect = get_vdi_by_uuid
        mock_session.xenapi.VDI.db_introduce.side_effect = db_introduce

        sr = self.create_LVMSR(master=True, command='sr_attach',
                                sr_uuid=sr_uuid,
                                extra_params={'driver_params': {'type': 'double'}, 'vdi_ref': 'vdi1_ref'})
        os.makedirs(sr.path)

        # Act (1)
        # This introduces the metadata volume
        sr.attach(sr.uuid)

        # Create and check snapshot in metadata
        vdis_info = {}
        def addVdi(vdi_info):
            uuid = vdi_info['uuid']
            metadata[uuid] = {
                'uuid': uuid,
                'is_a_snapshot': vdi_info['is_a_snapshot'],
                'snapshot_of': vdi_info['snapshot_of'],
                'vdi_type':  vdi_info['vdi_type'],
                'name_label': vdi_info['name_label'],
                'name_description': vdi_info['name_description'],
                'type': vdi_info['type'],
                'read_only':  False,
                'managed': True
                }
            vdi_data['vdi3_ref']['snapshot_of'] = 'vdi3_ref'
            vdi_data['vdi3_ref']['is_a_snapshot'] = vdi_info['is_a_snapshot']
            vdis_info.update({uuid: lvmcowutil.VDIInfo(uuid)})

        def write_metadata(sr_info, vdi_info):
            for item in vdi_info.items():
                metadata[item[0]] = {
                    'uuid': item[1]['uuid'],
                    'is_a_snapshot': item[1]['is_a_snapshot'],
                    'snapshot_of': item[1]['snapshot_of'],
                    'vdi_type': item[1]['vdi_type'],
                    'name_label': item[1]['name_label'],
                    'name_description': item[1]['name_description'],
                    'type': item[1]['type'],
                    'read_only': False,
                    'managed': True,
                }
            return metadata

        mock_metadata = self.stubout('LVMSR.LVMMetadataHandler')
        mock_metadata.return_value.addVdi.side_effect = addVdi
        mock_metadata.return_value.writeMetadata.side_effect = write_metadata

        self.stubout('journaler.Journaler.create')
        self.stubout('journaler.Journaler.remove')
        self.stubout('LVMSR.RefCounter.set')
        self.stubout('LVMSR.RefCounter.put')

        vdi_uuid = get_vdi_data('uuid', 'vdi1_ref')

        for vdi_meta in vdi_data.values():
            vdis_info.update({vdi_meta['uuid']: lvmcowutil.VDIInfo(vdi_meta['uuid'])})
        mock_getVDIInfo.return_value = vdis_info

        mock_lv = lvutil.LVInfo('test-lv')
        mock_lv.size = 10240
        mock_lv.active = True
        mock_lv.hidden = False
        mock_lv.vdiType = VdiType.VHD

        mock_getVolumeInfo.return_value = {vdi_uuid: mock_lv}

        imageInfo = cowutil.CowImageInfo(vdi_uuid)
        imageInfo.hidden = False

        self.stubout('vhdutil.VhdUtil.getInfo', return_value=imageInfo)
        self.stubout('vhdutil.VhdUtil.getDepth', return_value=1)
        self.stubout('vhdutil.VhdUtil.setHidden')
        self.stubout('vhdutil.VhdUtil.snapshot')
        self.stubout('vhdutil.VhdUtil.getParent')
        self.stubout('vhdutil.VhdUtil.getSizePhys')

        mock_getAllInfoFromVG.return_value = {imageInfo.uuid: imageInfo}

        vdi = sr.vdi(vdi_uuid)
        vdi.vdi_type = VdiType.VHD
        mock_sr_util_pathexists.return_value = True
        def gen_uuid():
            return str(uuid.uuid4())
        mock_sr_util_gen_uuid.side_effect = gen_uuid

        snap = vdi.snapshot(sr.uuid, vdi_uuid)
        snapshot_of = metadata[get_vdi_data('uuid', 'vdi3_ref')]['snapshot_of']
        self.assertEqual(snapshot_of.startswith('OpaqueRef:'), False)

        # Update SR metadata and recheck snapshot field
        metadata = {}
        sr.updateSRMetadata('thick')
        snapshot_of = metadata[get_vdi_data('uuid', 'vdi3_ref')]['snapshot_of']
        self.assertEqual(snapshot_of.startswith('OpaqueRef:'), False)

    def _setup_scan_sr(self, sr_uuid, mock_xenapi, mock_lvm_cache,
                        mock_get_vg_stats, mock_scsi_get_size,
                        xapi_vdi_uuids):
        device_size = 100 * 1024 * 1024
        mock_get_vg_stats.return_value = {
            'physical_size': device_size,
            'physical_utilisation': 10 * 1024 * 1024}
        mock_scsi_get_size.return_value = device_size

        mock_session = mock_xenapi.xapi_local.return_value
        mock_session.xenapi.SR.get_sm_config.return_value = {
            'allocation': 'thick',
            'use_vhd': 'true'
        }

        vdi_refs = ['vdi_ref_%s' % u for u in xapi_vdi_uuids]
        mock_session.xenapi.SR.get_VDIs.return_value = vdi_refs
        uuid_map = {ref: u for ref, u in zip(vdi_refs, xapi_vdi_uuids)}
        mock_session.xenapi.VDI.get_uuid.side_effect = uuid_map.get

        sr = self.create_LVMSR(master=True, command='sr_scan',
                                sr_uuid=sr_uuid)
        sr.mdexists = True
        return sr, mock_session

    @mock.patch('LVMSR.cleanup', autospec=True)
    @mock.patch('LVMSR.IPCFlag', autospec=True)
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('LVMSR.SR.XenAPI')
    @testlib.with_context
    def test_scan_stale_metadata_lv_missing_removes_from_metadata(
            self,
            context,
            mock_xenapi,
            mock_lock,
            mock_ipc,
            mock_cleanup):
        sr_uuid = str(uuid.uuid4())
        self.stubout('LVMSR.lvutil._checkVG')
        mock_lvm_cache = self.stubout('LVMSR.lvmcache.LVMCache')
        mock_get_vg_stats = self.stubout('LVMSR.lvutil._getVGstats')
        mock_scsi_get_size = self.stubout('LVMSR.scsiutil.getsize')
        self.stubout('LVMSR.lvutil.cmd_lvm')
        mock_cleanup.SR.TMP_RENAME_PREFIX = cleanup.SR.TMP_RENAME_PREFIX

        stale_vdi_uuid = str(uuid.uuid4())
        xapi_vdi_uuids = []

        sr, mock_session = self._setup_scan_sr(
            sr_uuid, mock_xenapi, mock_lvm_cache,
            mock_get_vg_stats, mock_scsi_get_size, xapi_vdi_uuids)

        mock_lvm_cache.return_value.checkLV.return_value = None

        stale_meta = {
            'vdi_key_0': {
                'uuid': stale_vdi_uuid,
                'is_a_snapshot': 0,
                'snapshot_of': '',
                'vdi_type': VdiType.VHD,
                'name_label': 'StaleVDI',
                'name_description': 'stale',
                'type': 'User',
                'read_only': False,
                'managed': True,
            }
        }

        with mock.patch('LVMSR.LVMMetadataHandler',
                        autospec=True) as mock_meta, \
             mock.patch('LVMSR.LvmCowUtil.getVDIInfo',
                        return_value={}), \
             mock.patch('LVMSR.lvutil._getVGstats',
                        return_value={'physical_size': 100 * 1024 * 1024,
                                      'physical_utilisation': 0}):
            mock_meta.return_value.getMetadata.return_value = [
                None, stale_meta]
            sr.scan(sr_uuid)

            mock_meta.return_value.deleteVdiFromMetadata.assert_called_once_with(
                stale_vdi_uuid)
            mock_session.xenapi.VDI.db_introduce.assert_not_called()

    @mock.patch('LVMSR.cleanup', autospec=True)
    @mock.patch('LVMSR.IPCFlag', autospec=True)
    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('LVMSR.SR.XenAPI')
    @testlib.with_context
    def test_scan_metadata_vdi_not_in_xapi_lv_exists(
            self,
            context,
            mock_xenapi,
            mock_lock,
            mock_ipc,
            mock_cleanup):
        sr_uuid = str(uuid.uuid4())
        self.stubout('LVMSR.lvutil._checkVG')
        mock_lvm_cache = self.stubout('LVMSR.lvmcache.LVMCache')
        mock_get_vg_stats = self.stubout('LVMSR.lvutil._getVGstats')
        mock_scsi_get_size = self.stubout('LVMSR.scsiutil.getsize')
        self.stubout('LVMSR.lvutil.cmd_lvm')
        mock_cleanup.SR.TMP_RENAME_PREFIX = cleanup.SR.TMP_RENAME_PREFIX

        new_vdi_uuid = str(uuid.uuid4())
        xapi_vdi_uuids = []

        sr, mock_session = self._setup_scan_sr(
            sr_uuid, mock_xenapi, mock_lvm_cache,
            mock_get_vg_stats, mock_scsi_get_size, xapi_vdi_uuids)

        mock_lvm_cache.return_value.checkLV.return_value = True
        mock_lvm_cache.return_value.getSize.return_value = 10240
        mock_session.xenapi.VDI.db_introduce.return_value = 'new_vdi_ref'

        new_vdi_meta = {
            'vdi_key_0': {
                'uuid': new_vdi_uuid,
                'is_a_snapshot': 0,
                'snapshot_of': '',
                'vdi_type': VdiType.RAW,
                'name_label': 'NewVDI',
                'name_description': 'new',
                'type': 'User',
                'read_only': False,
                'managed': True,
            }
        }

        with mock.patch('LVMSR.LVMMetadataHandler',
                        autospec=True) as mock_meta, \
             mock.patch('LVMSR.LvmCowUtil.getVDIInfo',
                        return_value={}), \
             mock.patch('LVMSR.lvutil._getVGstats',
                        return_value={'physical_size': 100 * 1024 * 1024,
                                      'physical_utilisation': 0}):
            mock_meta.return_value.getMetadata.return_value = [
                None, new_vdi_meta]
            sr.scan(sr_uuid)

            mock_meta.return_value.deleteVdiFromMetadata.assert_not_called()
            mock_session.xenapi.VDI.db_introduce.assert_called_once()
            call_args = mock_session.xenapi.VDI.db_introduce.call_args
            self.assertEqual(call_args[0][0], new_vdi_uuid)


class TestLVMVDI(unittest.TestCase, Stubs):
    @override
    def setUp(self) -> None:
        self.init_stubs()

        getInfo_patcher = mock.patch('vhdutil.VhdUtil.getInfo')
        self.mock_getInfo = getInfo_patcher.start()

        getAllInfoFromVG_patcher = mock.patch('vhdutil.VhdUtil.getAllInfoFromVG', autospec=True)
        self.mock_getAllInfoFromVG = getAllInfoFromVG_patcher.start()

        getDepth_patcher = mock.patch('vhdutil.VhdUtil.getDepth')
        self.mock_getDepth = getDepth_patcher.start()

        setHidden_patcher = mock.patch('vhdutil.VhdUtil.setHidden', autospec=True)
        self.mock_setHidden = setHidden_patcher.start()

        snapshot_patcher = mock.patch('vhdutil.VhdUtil.snapshot')
        self.mock_snapshot = snapshot_patcher.start()

        getParent_patcher = mock.patch('vhdutil.VhdUtil.getParent')
        self.getParent = getParent_patcher.start()

        getSizePhys_patcher = mock.patch('vhdutil.VhdUtil.getSizePhys', autospec=True)
        self.mock_getSizePhys = getSizePhys_patcher.start()

        mock_getVDIInfo_patcher = mock.patch('LVMSR.LvmCowUtil.getVDIInfo')
        self.mock_getVDIInfo = mock_getVDIInfo_patcher.start()

        mock_getVolumeInfo_patcher = mock.patch('LVMSR.LvmCowUtil.getVolumeInfo')
        self.mock_getVolumeInfo = mock_getVolumeInfo_patcher.start()

        mock_deflate_patcher = mock.patch('LVMSR.LvmCowUtil.deflate', autospec=True)
        self.mock_deflate = mock_deflate_patcher.start()

        lvutil_patcher = mock.patch('LVMSR.lvutil', autospec=True)
        self.mock_lvutil = lvutil_patcher.start()
        self.mock_lvutil.calcSizeLV.return_value = 4 * 1024 * 1024
        vdi_util_patcher = mock.patch('VDI.util', autospec=True)
        self.mock_vdi_util = vdi_util_patcher.start()
        sr_util_patcher = mock.patch('LVMSR.util')
        self.mock_sr_util = sr_util_patcher.start()
        self.mock_sr_util.gen_uuid.side_effect = str(uuid.uuid4())
        self.mock_sr_util.roundup.return_value = 4 * 1024 * 1024
        xmlrpclib_patcher = mock.patch('VDI.xmlrpc.client', autospec=True)
        self.mock_xmlrpclib = xmlrpclib_patcher.start()
        cbtutil_patcher = mock.patch('VDI.cbtutil', autospec=True)
        self.mock_cbtutil = cbtutil_patcher.start()
        doexec_patcher = mock.patch('util.doexec', autospec=True)
        self.mock_doexec = doexec_patcher.start()

        self.stubout('lvmcache.LVMCache')
        self.stubout('LVMSR.LVMSR._ensureSpaceAvailable')
        self.stubout('journaler.Journaler.create')
        self.stubout('journaler.Journaler.remove')
        self.stubout('LVMSR.RefCounter.set')
        self.stubout('LVMSR.RefCounter.put')
        self.stubout('LVMSR.LVMMetadataHandler')

        self.addCleanup(mock.patch.stopall)

    @override
    def tearDown(self) -> None:
        self.remove_stubs()

    def create_LVMSR(self):
        srcmd = mock.Mock()
        srcmd.dconf = {'device': '/dev/bar'}
        srcmd.params = {'command': 'foo', 'session_ref': 'some session ref'}
        return LVMSR.LVMSR(srcmd, "some SR UUID")

    def get_dummy_vdi(self, vdi_uuid):
        self.mock_getVDIInfo.return_value = {vdi_uuid: lvmcowutil.VDIInfo(vdi_uuid)}

        mock_lv =  lvutil.LVInfo('test-lv')
        mock_lv.size = 10240
        mock_lv.active = True
        mock_lv.hidden = False
        mock_lv.vdiType = VdiType.VHD

        self.mock_getVolumeInfo.return_value = {vdi_uuid: mock_lv}

        return mock_lv

    def get_dummy_vhd(self, vdi_uuid, hidden):
        test_imageInfo = cowutil.CowImageInfo(vdi_uuid)
        test_imageInfo.hidden = hidden
        self.mock_getInfo.return_value = test_imageInfo

    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_clone_success(self, mock_xenapi, mock_lock):
        """
        Successfully create clone
        """
        import sys

        # Arrange
        xapi_session = mock_xenapi.xapi_local.return_value
        xapi_session.xenapi.VDI.get_sm_config.return_value = {}
        vdi_uuid = 'some VDI UUID'
        mock_lv = self.get_dummy_vdi(vdi_uuid)
        self.get_dummy_vhd(vdi_uuid, False)

        sr = self.create_LVMSR()
        sr.isMaster = True
        sr.legacyMode = False
        sr.srcmd.params = {'vdi_ref': 'test ref'}

        self.mock_sr_util.pathexists.side_effect = [
            False, # SR UUID/LV-some VDI UUID
            False, # SR UUID/VHD-some VDI UUID
            False, # SR_UUID/QCOW2-some VDI UUID
            True,  # SR UUID/test-lv
            False, # SR UUID/LV-some VDI UUID
            True,  # SR UUID/VHD-some VDI UUID
            False, # SR UUID/QCOW2-SOME VDI UUID
            False, # SR UUID/LV-x
            True,  # SR UUID/VHD-x
            False, # SR UUID/QCOW2-x
        ]

        vdi = sr.vdi('some VDI UUID')

        self.mock_getDepth.return_value = 1

        # Act
        clone = vdi.clone(sr.uuid, 'some VDI UUID')

        # Assert
        self.assertIsNotNone(clone)

    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_snapshot_attached_success(self, mock_xenapi, mock_lock):
        """
        LVMSR.snapshot, attached on host, no CBT
        """
        # Arrange
        xapi_session = mock_xenapi.xapi_local.return_value
        xapi_session.xenapi.VDI.get_sm_config.return_value = {}

        vdi_uuid = 'some VDI UUID'
        mock_lv = self.get_dummy_vdi(vdi_uuid)
        self.get_dummy_vhd(vdi_uuid, False)

        sr = self.create_LVMSR()
        sr.isMaster = True
        sr.legacyMode = False
        sr.srcmd.params = {
            'vdi_ref': 'test ref',
            'driver_params': {
                'type': 'double'}
            }
        sr.cmd = "vdi_snapshot"

        self.mock_sr_util.pathexists.side_effect = [
            False, # SR UUID/LV-some VDI UUID
            False, # SR UUID/VHD-some VDI UUID
            False, # SR_UUID/QCOW2-some VDI UUID
            True,  # SR UUID/test-lv
            False, # SR UUID/LV-some VDI UUID
            True,  # SR UUID/VHD-some VDI UUID
            False, # SR UUID/QCOW2-SOME VDI UUID
            False, # SR UUID/LV-x
            True,  # SR UUID/VHD-x
            False, # SR UUID/QCOW2-x
        ]

        vdi = sr.vdi('some VDI UUID')
        vdi.vdi_type = VdiType.VHD
        self.mock_sr_util.get_hosts_attached_on.return_value = ["hostref2"]
        self.mock_sr_util.get_this_host_ref.return_value = ["hostref1"]
        self.mock_getDepth.return_value = 1

        # Act
        snap = vdi.snapshot(sr.uuid, "Dummy UUID")

        # Assert
        self.assertIsNotNone(snap)

    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_snapshot_attached_cbt_success(self, mock_xenapi, mock_lock):
        """
        LVMSR.snapshot, attached on host, with CBT
        """
        # Arrange
        xapi_session = mock_xenapi.xapi_local.return_value
        xapi_session.xenapi.VDI.get_sm_config.return_value = {}

        vdi_uuid = 'some VDI UUID'
        mock_lv = self.get_dummy_vdi(vdi_uuid)
        self.get_dummy_vhd(vdi_uuid, False)

        sr = self.create_LVMSR()
        sr.isMaster = True
        sr.legacyMode = False
        sr.srcmd.params = {
            'vdi_ref': 'test ref',
            'driver_params': {
                'type': 'double'}
            }
        sr.cmd = "vdi_snapshot"

        self.mock_sr_util.pathexists.side_effect = [
            False, # SR UUID/LV-some VDI UUID
            False, # SR UUID/VHD-some VDI UUID
            False, # SR_UUID/QCOW2-some VDI UUID
            True,  # SR UUID/test-lv
            False, # SR UUID/LV-some VDI UUID
            True,  # SR UUID/VHD-some VDI UUID
            False, # SR UUID/QCOW2-SOME VDI UUID
            False, # SR UUID/LV-x
            True,  # SR UUID/VHD-x
            False, # SR UUID/QCOW2-x
        ]

        vdi = sr.vdi('some VDI UUID')
        vdi.vdi_type = VdiType.VHD
        self.mock_sr_util.get_hosts_attached_on.return_value = ["hostref2"]
        self.mock_sr_util.get_this_host_ref.return_value = ["hostref1"]
        self.mock_vdi_util.sr_get_capability.return_value = {
            'VDI_CONFIG_CBT'}
        self.mock_getDepth.return_value = 1

        # Act
        with mock.patch('lock.Lock'):
            snap = vdi.snapshot(sr.uuid, "Dummy UUID")

        # Assert
        self.assertIsNotNone(snap)
        self.assertEqual(self.mock_cbtutil.set_cbt_child.call_count, 3)

    @mock.patch('lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_update_slaves_on_cbt_disable(self, mock_xenapi, mock_lock):
        """
        Ensure we tell the supporter host when we disable CBT for one of its VMs
        """
        # Arrange
        xapi_session = mock_xenapi.xapi_local.return_value

        vdi_uuid = str(uuid.uuid4)
        mock_lv = self.get_dummy_vdi(vdi_uuid)
        self.get_dummy_vhd(vdi_uuid, False)

        sr = self.create_LVMSR()
        sr.isMaster = True

        self.mock_sr_util.pathexists.side_effect = [
            False, # SR UUID/LV-some VDI UUID
            False, # SR UUID/VHD-some VDI UUID
            False, # SR_UUID/QCOW2-some VDI UUID
            True,  # SR UUID/test-lv
            False, # SR UUID/LV-some VDI UUID
            True,  # SR UUID/VHD-some VDI UUID
            False, # SR UUID/QCOW2-SOME VDI UUID
            False, # SR UUID/LV-x
            True,  # SR UUID/VHD-x
            False, # SR UUID/QCOW2-x
        ]

        vdi = sr.vdi(vdi_uuid)
        vdi.vdi_type = VdiType.VHD

        self.mock_sr_util.get_this_host_ref.return_value = 'ref1'
        self.mock_sr_util.get_hosts_attached_on.return_value = ['ref2']

        # Act
        log_file_path = "test_log_path"
        vdi.update_slaves_on_cbt_disable(log_file_path)

        # Assert
        self.assertEqual(1, xapi_session.xenapi.host.call_plugin.call_count)
        xapi_session.xenapi.host.call_plugin.assert_has_calls([
            mock.call('ref2', 'on-slave', 'multi', mock.ANY)
        ])

    @mock.patch('LVMSR.lock.Lock', autospec=True)
    @mock.patch('SR.XenAPI')
    def test_snapshot_secondary_success(self, mock_xenapi, mock_lock):
        """
        LVMSR.snapshot, attached on host with secondary mirror
        """
        # Arrange
        xapi_session = mock_xenapi.xapi_local.return_value
        xapi_session.xenapi.VDI.get_sm_config.return_value = {}

        vdi_ref = mock.MagicMock()
        xapi_session.xenapi.VDI.get_by_uuid.return_value = vdi_ref
        vdi_uuid = 'some VDI UUID'
        self.get_dummy_vdi(vdi_uuid)
        self.get_dummy_vhd(vdi_uuid, False)

        sr = self.create_LVMSR()
        sr.isMaster = True
        sr.legacyMode = False
        sr.srcmd.params = {
            'vdi_ref': 'test ref',
            'driver_params': {
                'type': 'double',
                'mirror': 'nbd:mirror_vbd/5/xvda'}
            }
        sr.cmd = "vdi_snapshot"

        self.mock_sr_util.pathexists.side_effect = [
            False, # SR UUID/LV-some VDI UUID
            False, # SR UUID/VHD-some VDI UUID
            False, # SR_UUID/QCOW2-some VDI UUID
            True,  # SR UUID/test-lv
            False, # SR UUID/LV-some VDI UUID
            True,  # SR UUID/VHD-some VDI UUID
            False, # SR UUID/QCOW2-SOME VDI UUID
            False, # SR UUID/LV-x
            True,  # SR UUID/VHD-x
            False, # SR UUID/QCOW2-x
        ]

        vdi = sr.vdi('some VDI UUID')
        vdi.vdi_type = VdiType.VHD
        self.mock_sr_util.get_hosts_attached_on.return_value = ["hostref2"]
        self.mock_sr_util.get_this_host_ref.return_value = ["hostref1"]
        self.mock_getDepth.return_value = 1

        # Act
        with mock.patch('lock.Lock'):
            snap = vdi.snapshot(sr.uuid, "Dummy UUID")

        # Assert
        self.assertIsNotNone(snap)
        xapi_session.xenapi.VDI.add_to_other_config.assert_called_once_with(
            vdi_ref, cleanup.VDI.DB_LEAFCLSC, cleanup.VDI.LEAFCLSC_DISABLED)


GiB = 1024 * 1024 * 1024
MiB = 1024 * 1024


class TestCBTLogSize(unittest.TestCase):
    def test_minimum(self):
        self.assertEqual(LVMSR.calcCBTLogSize(0), 4 * MiB)
        self.assertEqual(LVMSR.calcCBTLogSize(1 * GiB), 4 * MiB)
        # Biggest VHD: 4080 KiB of bitmap + header
        self.assertEqual(LVMSR.calcCBTLogSize(2040 * GiB), 4 * MiB)

    def test_header_counted(self):
        # 4 MiB of bitmap, the header doesn't fit in 4 MiB
        self.assertEqual(LVMSR.calcCBTLogSize(2048 * GiB), 8 * MiB)

    def test_big_sizes(self):
        self.assertEqual(LVMSR.calcCBTLogSize(3 * 1024 * GiB), 8 * MiB)
        self.assertEqual(LVMSR.calcCBTLogSize(16 * 1024 * GiB), 36 * MiB)
        self.assertEqual(LVMSR.calcCBTLogSize(64 * 1024 * GiB), 132 * MiB)

    def test_bitmap_fits(self):
        # Same computation as bitmap_size() of blktap
        for size in [1, 300 * GiB + 512, 2048 * GiB - 512, 2048 * GiB + 512,
                     (1 << 45) + 64 * 1024 + 1]:
            blocks = -(-size // (64 * 1024))
            needed = 48 + -(-blocks // 8)
            log_size = LVMSR.calcCBTLogSize(size)
            self.assertGreaterEqual(log_size, needed)
            self.assertEqual(log_size % lvutil.LVM_SIZE_INCREMENT, 0)

    def test_ensure_cbt_space(self):
        sr = mock.MagicMock()
        LVMSR.LVMSR.ensureCBTSpace(sr, 3 * 1024 * GiB)
        sr._ensureSpaceAvailable.assert_called_once_with(8 * MiB)


class TestLVMVDIResize(unittest.TestCase):
    HOST_REF = 'OpaqueRef:host'

    def patch(self, *args, **kwargs):
        patcher = mock.patch(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    @override
    def setUp(self):
        self.mock_util = self.patch('LVMSR.util')
        self.patch('VDI.util', self.mock_util)
        self.mock_check = self.patch('LVMSR.RefCounter.checkLocked')
        self.mock_resize_cbt = self.patch('VDI.VDI.resize_cbt')
        self.patch('VDI.VDI.get_params', autospec=True, return_value='params')
        self.mock_pause = self.patch('blktap2.VDI.tap_pause_all_or_none', return_value=True)
        self.mock_unpause = self.patch('blktap2.VDI.tap_unpause', return_value=True)

        self.mock_util.roundup.side_effect = lambda inc, size: -(-size // inc) * inc
        self.mock_util.get_vdi_migration.return_value = None
        # util is a mock: raise the real exception
        self.mock_util.SMException = util.SMException
        self.attach_on()

    def attach_on(self, *hosts):
        self.mock_util.get_hosts_attached_on.return_value = list(hosts)

    def create_vdi(self, vdi_type=VdiType.VHD, provision='thick'):
        vdi = LVMSR.LVMVDI.__new__(LVMSR.LVMVDI)
        vdi.sr = mock.MagicMock()
        vdi.sr.is_shared.return_value = False
        vdi.sr.provision = provision
        vdi.sr.uuid = 'some SR UUID'
        vdi.sr.srcmd.params = {'vdi_ref': 'vdi ref'}
        vdi.sr.lvmCache.getSize.return_value = 12 * GiB
        vdi.session = mock.MagicMock()
        vdi.uuid = 'some VDI UUID'
        vdi.vdi_type = vdi_type
        vdi.lvname = 'VHD-some VDI UUID'
        vdi.path = '/dev/VG_XenStorage-some SR UUID/VHD-some VDI UUID'
        vdi.hidden = False
        vdi.size = 10 * GiB
        # Fully inflated thin VDI or thick VDI.
        vdi.utilisation = 10 * GiB + 8 * MiB
        vdi.cowutil = mock.MagicMock()
        vdi.cowutil.validateAndRoundImageSize.side_effect = lambda size: size
        vdi.cowutil.getSizeVirt.return_value = 12 * GiB
        vdi.cowutil.getParentChain.return_value = {vdi.uuid: vdi.lvname, 'parent': 'parent LV'}
        vdi.lvmcowutil = mock.MagicMock()
        vdi.lvmcowutil.calcVolumeSize.side_effect = lambda size: size + 8 * MiB
        vdi._loadThis = mock.MagicMock()
        vdi._get_blocktracking_status = mock.MagicMock(return_value=False)
        return vdi

    def enable_cbt(self, vdi, log_size=4 * MiB):
        vdi._get_blocktracking_status.return_value = True
        cbt_log = vdi.uuid + '.cbtlog'
        sizes = {vdi.lvname: 12 * GiB, cbt_log: log_size}
        vdi.sr.lvmCache.getSize.side_effect = lambda name: sizes[name]
        return cbt_log

    def test_resize_detached_thin_stays_deflated(self):
        vdi = self.create_vdi(provision='thin')

        self.assertEqual(vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB), 'params')

        self.mock_util.get_vdi_migration.assert_not_called()
        self.mock_pause.assert_not_called()
        vdi.lvmcowutil.inflate.assert_not_called()
        vdi.cowutil.setSizeVirtFast.assert_called_once_with(vdi.path, 12 * GiB)

    def test_resize_attached_thin(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi(provision='thin')

        manager = mock.Mock()
        manager.attach_mock(self.mock_pause, 'pause')
        manager.attach_mock(vdi.lvmcowutil.inflate, 'inflate')
        manager.attach_mock(vdi.cowutil.setSizeVirtFast, 'setSizeVirtFast')
        manager.attach_mock(self.mock_resize_cbt, 'resize_cbt')
        manager.attach_mock(self.mock_unpause, 'unpause')

        vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        # The VDI stays inflated
        self.assertEqual(
            [c[0] for c in manager.mock_calls],
            ['pause', 'inflate', 'setSizeVirtFast', 'resize_cbt', 'unpause'])
        vdi.lvmcowutil.inflate.assert_called_once_with(
            vdi.sr.journaler, vdi.sr.uuid, vdi.uuid, VdiType.VHD, 12 * GiB + 8 * MiB)
        self.mock_unpause.assert_called_once_with(
            vdi.session, vdi.sr.uuid, vdi.uuid, resize=True)

    def test_resize_attached_raw(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi(vdi_type=VdiType.RAW)

        vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        vdi.sr.lvmCache.setSize.assert_called_once_with(vdi.lvname, 12 * GiB)
        self.mock_unpause.assert_called_once_with(
            vdi.session, vdi.sr.uuid, vdi.uuid, resize=True)

    def test_resize_attached_on_shared_sr(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi()
        vdi.sr.is_shared.return_value = True

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        self.assertEqual(e.exception.errno, 79)  # VDISize
        self.mock_pause.assert_not_called()
        vdi.lvmcowutil.inflate.assert_not_called()
        vdi.cowutil.setSizeVirtFast.assert_not_called()

    def test_resize_detached_qcow2_activates_chain(self):
        self.mock_check.return_value = (0, 0)
        vdi = self.create_vdi(vdi_type=VdiType.QCOW2)

        vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        # Temporary activations, undone by SR.cleanup()
        self.assertEqual(vdi.sr.lvActivator.mock_calls, [
            mock.call.activate(vdi.uuid, vdi.lvname, True, False),
            mock.call.activate('parent', 'parent LV', False, False)])

    def test_resize_attached_qcow2_keeps_chain_active(self):
        self.attach_on(self.HOST_REF)
        self.mock_check.return_value = (0, 1)
        vdi = self.create_vdi(vdi_type=VdiType.QCOW2)

        vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        # Nothing that SR.cleanup() would deactivate under the tapdisk
        self.assertEqual(vdi.sr.lvActivator.mock_calls, [])
        vdi.cowutil.setSizeVirtFast.assert_called_once_with(vdi.path, 12 * GiB)

    def test_resize_attached_failure_unpauses(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi()
        error = Exception('resize failed')
        vdi.cowutil.setSizeVirtFast.side_effect = error

        with self.assertRaises(Exception) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        self.assertIs(e.exception, error)
        self.mock_unpause.assert_called_once_with(
            vdi.session, vdi.sr.uuid, vdi.uuid, resize=False)

    def test_resize_attached_during_migration(self):
        self.attach_on(self.HOST_REF)
        self.mock_util.get_vdi_migration.return_value = 'pool_migrate'
        vdi = self.create_vdi()
        vdi._get_blocktracking_status.return_value = True

        with self.assertRaises(xs_errors.SROSError) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        self.assertEqual(e.exception.errno, 79)  # VDISize
        self.assertIn('pool_migrate in progress', str(e.exception))
        self.mock_util.get_vdi_migration.assert_called_once_with(vdi.session, vdi.uuid)
        self.mock_pause.assert_not_called()
        vdi.sr.lvmCache.setSize.assert_not_called()
        vdi.cowutil.setSizeVirtFast.assert_not_called()
        self.mock_resize_cbt.assert_not_called()

    def test_resize_pause_failure(self):
        self.attach_on(self.HOST_REF)
        self.mock_pause.side_effect = None
        self.mock_pause.return_value = False
        vdi = self.create_vdi()

        with self.assertRaises(util.SMException) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        # Nothing changed
        self.assertIn('failed to pause', str(e.exception))
        self.mock_unpause.assert_not_called()
        vdi.lvmcowutil.inflate.assert_not_called()
        vdi.cowutil.setSizeVirtFast.assert_not_called()

    def test_resize_cbt_log_grown(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi()
        cbt_log = self.enable_cbt(vdi)
        new_size = 3 * 1024 * GiB
        vdi.cowutil.getSizeVirt.return_value = new_size

        manager = mock.Mock()
        manager.attach_mock(vdi.sr.lvmCache.setSize, 'setSize')
        manager.attach_mock(self.mock_pause, 'pause')

        vdi.resize(vdi.sr.uuid, vdi.uuid, new_size)

        # The bitmap of 3 TiB (6 MiB) doesn't fit in 4 MiB: the log is grown
        # before pausing, to the size of a log created for 3 TiB.
        self.assertEqual(manager.mock_calls[:2], [
            mock.call.setSize(cbt_log, 8 * MiB),
            mock.call.pause(vdi.session, vdi.sr.uuid, vdi.uuid)])

    def test_resize_cbt_log_big_enough(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi()
        cbt_log = self.enable_cbt(vdi)
        new_size = 300 * GiB
        vdi.cowutil.getSizeVirt.return_value = new_size

        # The bitmap of 300 GiB (600 KiB) fits in 4 MiB
        vdi.resize(vdi.sr.uuid, vdi.uuid, new_size)

        self.assertNotIn(mock.call(cbt_log, mock.ANY), vdi.sr.lvmCache.setSize.call_args_list)

    def test_resize_detached_cbt_log_grown(self):
        vdi = self.create_vdi()
        cbt_log = self.enable_cbt(vdi)
        new_size = 3 * 1024 * GiB
        vdi.cowutil.getSizeVirt.return_value = new_size

        manager = mock.Mock()
        manager.attach_mock(vdi.sr.lvmCache.setSize, 'setSize')
        manager.attach_mock(self.mock_resize_cbt, 'resize_cbt')

        vdi.resize(vdi.sr.uuid, vdi.uuid, new_size)

        # Offline too, the log must hold the bitmap before resize_cbt writes it
        self.assertEqual(manager.mock_calls, [
            mock.call.setSize(cbt_log, 8 * MiB),
            mock.call.resize_cbt(vdi.sr.uuid, vdi.uuid, new_size)])
        self.mock_pause.assert_not_called()

    def test_resize_unpause_failure_after_resize(self):
        self.attach_on(self.HOST_REF)
        self.mock_unpause.return_value = False
        vdi = self.create_vdi()

        with self.assertRaises(util.SMException) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        self.assertIn('resized but failed to unpause', str(e.exception))
        vdi.session.xenapi.VDI.set_virtual_size.assert_called_once_with(
            'vdi ref', str(12 * GiB))
        self.mock_unpause.assert_called_once_with(
            vdi.session, vdi.sr.uuid, vdi.uuid, resize=True)

    def test_resize_failure_and_unpause_failure_keeps_error(self):
        self.attach_on(self.HOST_REF)
        self.mock_unpause.return_value = False
        vdi = self.create_vdi()
        error = Exception('resize failed')
        vdi.cowutil.setSizeVirtFast.side_effect = error

        with self.assertRaises(util.SMException) as e:
            vdi.resize(vdi.sr.uuid, vdi.uuid, 12 * GiB)

        self.assertIn('failed to unpause', str(e.exception))
        self.assertIn('resize failed', str(e.exception))
        self.assertIs(e.exception.__cause__, error)

    def test_resize_space_check_counts_cbt_log(self):
        self.attach_on(self.HOST_REF)
        vdi = self.create_vdi()
        self.enable_cbt(vdi)
        new_size = 3 * 1024 * GiB
        vdi.sr._ensureSpaceAvailable.side_effect = xs_errors.XenError('SRNoSpace')

        with self.assertRaises(xs_errors.SROSError):
            vdi.resize(vdi.sr.uuid, vdi.uuid, new_size)

        # The VDI LV grows by 3 TiB - 10 GiB, the CBT log from 4 to 8 MiB
        vdi.sr._ensureSpaceAvailable.assert_called_once_with(
            new_size - 10 * GiB + 4 * MiB)
        vdi.sr.lvmCache.setSize.assert_not_called()
        self.mock_pause.assert_not_called()
