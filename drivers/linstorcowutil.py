#!/usr/bin/env python3
#
# Copyright (C) 2020  Vates SAS - ronan.abhamon@vates.fr
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

from sm_typing import Any, Callable, Dict, IO, List, Optional, override

from linstorjournaler import LinstorJournaler
from linstorvolumemanager import LinstorVolumeManager, LinstorVolumeManagerError, LinstorVolumeOpeners

from concurrent.futures import ThreadPoolExecutor
import base64
import contextlib
import errno
import json
import socket
import threading
import time

from cowutil import CowImageInfo, CowUtil, getCowUtil
import util
import xs_errors

from vditype import VdiType

MANAGER_PLUGIN = 'linstor-manager'

MULTI_MAX_WORKERS = 4

def call_remote_method(session, host_ref, method, args):
    try:
        response = session.xenapi.host.call_plugin(
            host_ref, MANAGER_PLUGIN, method, args
        )
    except Exception as e:
        util.SMlog('call-plugin on {} ({} with {}) exception: {}'.format(
            host_ref, method, args, e
        ))
        raise util.SMException(str(e))

    util.SMlog('call-plugin on {} ({} with {}) returned: {}'.format(
        host_ref, method, args, response
    ))

    return response


class LinstorCallException(util.SMException):
    def __init__(self, cmd_err):
        self.cmd_err = cmd_err

    @override
    def __str__(self) -> str:
        return str(self.cmd_err)


class ErofsLinstorCallException(LinstorCallException):
    pass


class NoDataLinstorCallException(LinstorCallException):
    pass


class NoPathLinstorCallException(LinstorCallException):
    pass


def log_successful_call(target_host, device_path, vdi_uuid, remote_method, response):
    util.SMlog('Successful access on {} for device {} ({}): `{}` => {}'.format(
        target_host, device_path, vdi_uuid, remote_method, str(response)
    ), priority=util.LOG_DEBUG)

def log_failed_call(target_host, next_target, device_path, vdi_uuid, remote_method, e):
    util.SMlog('Failed to call method on {} for device {} ({}): {}. Trying accessing on {}... (cause: {})'.format(
        target_host, device_path, vdi_uuid, remote_method, next_target, e
    ), priority=util.LOG_DEBUG)

def linstorhostcall(local_method, remote_method=None):
    if not remote_method:
        remote_method = local_method

    def decorated(response_parser):
        def wrapper(*args, **kwargs):
            self = args[0]
            vdi_uuid = args[1]

            device_path = self._linstor.build_device_path(
                self._linstor.get_volume_name(vdi_uuid)
            )

            if not self._session:
                return self._call_local_method(local_method, device_path, *args[2:], **kwargs)

            remote_args = {
                'devicePath': device_path,
                'groupName': self._linstor.group_name,
                'vdiType': self._vdi_type
            }
            remote_args.update(**kwargs)
            remote_args = {str(key): str(value) for key, value in remote_args.items()}

            this_host_ref = util.get_this_host_ref(self._session)
            def call_method(host_label, host_ref):
                if host_ref == this_host_ref:
                    return self._call_local_method(local_method, device_path, *args[2:], **kwargs)
                response = call_remote_method(self._session, host_ref, remote_method, remote_args)
                log_successful_call(host_label, device_path, vdi_uuid, remote_method, response)
                return response_parser(self, vdi_uuid, response)

            # 1. Try on attached host.
            try:
                host_ref_attached = next(iter(util.get_hosts_attached_on(self._session, [vdi_uuid])), None)
                if host_ref_attached:
                    return call_method('attached host', host_ref_attached)
            except Exception as e:
                log_failed_call('attached host', 'master', device_path, vdi_uuid, remote_method, e)

            # 2. Try on master host.
            try:
                return call_method('master', util.get_master_ref(self._session))
            except Exception as e:
                log_failed_call('master', 'primary', device_path, vdi_uuid, remote_method, e)

            # 3. Try on a primary.
            hosts = self._get_hosts(remote_method, device_path)

            nodes, primary_hostname = self._linstor.find_up_to_date_diskful_nodes(vdi_uuid)
            if primary_hostname:
                try:
                    return call_method('primary', self._find_host_ref_from_hostname(hosts, primary_hostname))
                except Exception as remote_e:
                    self._raise_openers_exception(device_path, remote_e)

            log_failed_call('primary', 'another node', device_path, vdi_uuid, remote_method, 'no primary')

            # 4. Try on any host with local data.
            try:
                return call_method('another node', next(filter(None,
                    (self._find_host_ref_from_hostname(hosts, hostname) for hostname in nodes)
                ), None))
            except Exception as remote_e:
                self._raise_openers_exception(device_path, remote_e)

        return wrapper
    return decorated


def linstormodifier():
    def decorated(func):
        def wrapper(*args, **kwargs):
            self = args[0]

            ret = func(*args, **kwargs)
            self._linstor.invalidate_resource_cache()
            return ret
        return wrapper
    return decorated


class LinstorCowUtil:
    class Chain(object):
        def __init__(self, files: List[IO], leaf_path: str):
            self._files = files
            self._leaf_path = leaf_path

        @property
        def leaf_path(self) -> str:
            return self._leaf_path

        def close(self) -> None:
            for file in self._files:
                with contextlib.suppress(Exception):
                    file.close()

    def __init__(self, session, linstor, vdi_type: str):
        self._session = session
        self._linstor = linstor
        self._cowutil = getCowUtil(vdi_type)
        self._vdi_type = vdi_type

    @property
    def cowutil(self) -> CowUtil:
        return self._cowutil

    def create_chain_paths(
        self,
        vdi_uuid: str,
        readonly=False,
        cb_openers: Optional[Callable[[str, LinstorVolumeOpeners], Any]] = None
    ) -> Chain:
        # OPTIMIZE: Add a limit_to_first_allocated_block param to limit cowutil calls.
        # Useful for the snapshot code algorithm.

        files: List[IO] = []

        leaf_path = self._linstor.get_device_path(vdi_uuid)
        path = leaf_path
        try:
            while True:
                if not util.pathexists(path):
                    raise xs_errors.XenError(
                        'VDIUnavailable', opterr='Could not find: {}'.format(path)
                    )

                # Diskless path can be created on the fly, ensure we can open it.
                def check_volume_usable():
                    while True:
                        try:
                            files.append(open(path, 'r' if readonly else 'r+'))
                        except (IOError, OSError) as e:
                            if e.errno == errno.ENODATA:
                                time.sleep(2)
                                continue
                            if e.errno in (errno.EROFS, errno.EMEDIUMTYPE):
                                openers = self._linstor.get_volume_openers(vdi_uuid)
                                util.SMlog(f'Volume not attachable because used. Openers: {openers}')
                                if cb_openers:
                                    cb_openers(vdi_uuid, openers)
                            raise
                        break
                util.retry(check_volume_usable, 15, 2)

                vdi_uuid = self.get_info(vdi_uuid).parentUuid
                if not vdi_uuid:
                    break
                path = self._linstor.get_device_path(vdi_uuid)
                readonly = True  # Non-leaf is always readonly.
        except Exception as e:
            self.Chain(files, leaf_path).close()
            raise e

        return self.Chain(files, leaf_path)

    # --------------------------------------------------------------------------
    # Getters: read locally and try on another host in case of failure.
    # --------------------------------------------------------------------------

    def check(self, vdi_uuid, ignore_missing_footer=False, fast=False):
        kwargs = {
            'ignoreMissingFooter': ignore_missing_footer,
            'fast': fast
        }
        return self._check(vdi_uuid, **kwargs)

    @linstorhostcall('check')
    def _check(self, vdi_uuid, response):
        return CowUtil.CheckResult(int(response))

    def get_info(self, vdi_uuid, include_parent=True, store_info=False):
        # On a hit on the cache, the info comes from the KV store: `sizePhys` and
        # `sizeAllocated` aren't cached and stay `-1`.
        # On a miss, the image is read, and with `store_info` the result is written to the KV store for later.
        # For now, only the master during scan is setting `store_info` to `True`.
        # Other writers on an image will use `_updating_volume_image_info` to update the info in the cache.
        # Some callers will use `invalidate_volume_image_info` to invalidate the image cache.
        # With `include_parent=False`, we can't cache the value of `parent_uuid` and the cache won't be updated.
        cached_fields = self._linstor.get_volume_image_info(vdi_uuid)
        image_info = self._get_cached_volume_image_info(vdi_uuid, include_parent, cached_fields)
        if image_info:
            return image_info

        kwargs = {
            'includeParent': include_parent,
            'resolveParent': False
        }

        try:
            image_info = self._get_info(vdi_uuid, self._extract_uuid, **kwargs)
        except Exception as e:
            # Backward compatibility with non-QCOW2 versions.
            if not str(e).startswith("['UNKNOWN_XENAPI_PLUGIN_FUNCTION', 'getInfo']"):
                raise
            image_info = self._get_vhd_info(vdi_uuid, self._extract_uuid, **kwargs)

        # Diagnostic only, the image values will be returned (and stored with
        # `store_info`): log every cached field whose value differs from the
        # image.
        self._log_stale_cached_fields(vdi_uuid, cached_fields, image_info, include_parent)

        # Without parent, we can't store the complete info.
        if store_info and include_parent:
            self._store_volume_image_info_in_cache(vdi_uuid, image_info)
        return image_info

    @linstorhostcall('getInfo')
    def _get_info(self, vdi_uuid, response):
        return self._get_info_impl(vdi_uuid, response)

    # Backward compatibility with non-QCOW2 versions.
    @linstorhostcall('getVHDInfo')
    def _get_vhd_info(self, vdi_uuid, response):
        return self._get_info_impl(vdi_uuid, response)

    def _get_info_impl(self, vdi_uuid, response):
        obj = json.loads(response)

        image_info = CowImageInfo(vdi_uuid)
        image_info.sizeVirt = obj['sizeVirt']
        image_info.sizePhys = obj['sizePhys']
        if 'parentPath' in obj:
            image_info.parentPath = obj['parentPath']
            image_info.parentUuid = obj['parentUuid']
        image_info.hidden = obj['hidden']
        image_info.path = obj['path']

        return image_info

    @linstorhostcall('hasParent')
    def has_parent(self, vdi_uuid, response):
        return util.strtobool(response)

    def get_parent(self, vdi_uuid):
        return self._get_parent(vdi_uuid, self._extract_uuid)

    @linstorhostcall('getParent')
    def _get_parent(self, vdi_uuid, response):
        # response will be an empty string for a remote call, it would be `None` for a local
        # call so we transform it back to `None` here.
        return response or None

    @linstorhostcall('getSizeVirt')
    def get_size_virt(self, vdi_uuid, response):
        return int(response)

    @linstorhostcall('getMaxResizeSize')
    def get_max_resize_size(self, vdi_uuid, response):
        return int(response)

    @linstorhostcall('getSizePhys')
    def get_size_phys(self, vdi_uuid, response):
        return int(response)

    @linstorhostcall('getAllocatedSize')
    def get_allocated_size(self, vdi_uuid, response):
        return int(response)

    @linstorhostcall('getDepth')
    def get_depth(self, vdi_uuid, response):
        return int(response)

    @linstorhostcall('getKeyHash')
    def get_key_hash(self, vdi_uuid, response):
        return response or None

    @linstorhostcall('getBlockBitmap')
    def get_block_bitmap(self, vdi_uuid, response):
        return base64.b64decode(response)

    @linstorhostcall('_get_drbd_size', 'getDrbdSize')
    def get_drbd_size(self, vdi_uuid, response):
        return int(response)

    def _get_drbd_size(self, path):
        (ret, stdout, stderr) = util.doexec(['blockdev', '--getsize64', path])
        if ret == 0:
            return int(stdout.strip())
        raise util.SMException('Failed to get DRBD size: {}'.format(stderr))

    # --------------------------------------------------------------------------
    # Setters: only used locally.
    # --------------------------------------------------------------------------

    @linstormodifier()
    def create(self, path, size, static, msize=0):
        # A new image has no parent and is not hidden. `size` is already
        # rounded by `validateAndRoundImageSize`, it's the virtual size.
        with self._updating_volume_image_info(path, hidden=False, size_virt=size, parent_uuid=''):
            return self._call_local_method_or_fail(self._cowutil.create, path, size, static, msize)

    @linstormodifier()
    def set_size_phys(self, path, size, debug=True):
        return self._call_local_method_or_fail(self._cowutil.setSizePhys, path, size, debug)

    @linstormodifier()
    def set_parent(self, path, parentPath, parentRaw=False):
        with self._updating_volume_image_info(path, parent_uuid=self._extract_uuid(parentPath)):
            return self._call_local_method_or_fail(self._cowutil.setParent, path, parentPath, parentRaw)

    @linstormodifier()
    def set_hidden(self, path, hidden=True):
        with self._updating_volume_image_info(path, hidden=hidden):
            return self._call_local_method_or_fail(self._cowutil.setHidden, path, hidden)

    @linstormodifier()
    def set_key(self, path, key_hash):
        return self._call_local_method_or_fail(self._cowutil.setKey, path, key_hash)

    @linstormodifier()
    def kill_data(self, path):
        return self._call_local_method_or_fail(self._cowutil.killData, path)

    @linstormodifier()
    def snapshot(self, path, parent, parentRaw, msize=0, checkEmpty=True):
        # The image info is read in the new image: an empty parent can be
        # skipped, the image is then linked to the grandparent. If the read
        # fails, the entries stay invalid, the next scan reads the image.
        with self._updating_volume_image_info(path, hidden=None, size_virt=None, parent_uuid=None) as values:
            ret = self._call_local_method_or_fail(
                self._cowutil.snapshot, path, parent, parentRaw, msize, checkEmpty
            )
            try:
                image_info = self._call_local_method(self._cowutil.getInfo, path, self._extract_uuid)
                values.update(
                    hidden=image_info.hidden,
                    size_virt=image_info.sizeVirt,
                    parent_uuid=image_info.parentUuid or ''
                )
            except Exception as e:
                util.SMlog(f'Failed to read the image info of {path} after snapshot: {e}')
            return ret

    def inflate(self, journaler, vdi_uuid, vdi_path, new_size, old_size):
        # Only inflate if the LINSTOR volume capacity is not enough.
        new_size = LinstorVolumeManager.round_up_volume_size(new_size)
        if new_size <= old_size:
            return

        util.SMlog(
            'Inflate {} (size={}, previous={})'
            .format(vdi_path, new_size, old_size)
        )

        journaler.create(
            LinstorJournaler.INFLATE, vdi_uuid, old_size
        )
        self._linstor.resize_volume(vdi_uuid, new_size)

        result_size = self.get_drbd_size(vdi_uuid)
        if result_size < new_size:
            util.SMlog(
                'WARNING: Cannot inflate volume to {}B, result size: {}B'
                .format(new_size, result_size)
            )

        self._zeroize(vdi_path, result_size - self._cowutil.getFooterSize())
        self.set_size_phys(vdi_path, result_size, False)
        journaler.remove(LinstorJournaler.INFLATE, vdi_uuid)

    def deflate(self, vdi_path, new_size, old_size, zeroize=False):
        if zeroize:
            assert old_size > self._cowutil.getFooterSize()
            self._zeroize(vdi_path, old_size - self._cowutil.getFooterSize())

        new_size = LinstorVolumeManager.round_up_volume_size(new_size)
        if new_size >= old_size:
            return

        util.SMlog(
            'Deflate {} (new size={}, previous={})'
            .format(vdi_path, new_size, old_size)
        )

        self.set_size_phys(vdi_path, new_size)
        # TODO: Change the LINSTOR volume size using linstor.resize_volume.

    # --------------------------------------------------------------------------
    # Remote setters: write locally and try on another host in case of failure.
    # --------------------------------------------------------------------------

    @linstormodifier()
    def set_size_virt(self, path, size, jFile):
        kwargs = {
            'size': size,
            'jFile': jFile
        }
        with self._updating_volume_image_info(path, size_virt=size):
            return self._call_method(self._cowutil.setSizeVirt, 'setSizeVirt', path, use_parent=False, **kwargs)

    @linstormodifier()
    def set_size_virt_fast(self, path, size):
        kwargs = {
            'size': size
        }
        with self._updating_volume_image_info(path, size_virt=size):
            return self._call_method(
                self._cowutil.setSizeVirtFast, 'setSizeVirtFast', path, use_parent=False, **kwargs
            )

    @linstormodifier()
    def force_parent(self, path, parentPath, parentRaw=False):
        kwargs = {
            'parentPath': str(parentPath),
            'parentRaw': parentRaw
        }
        with self._updating_volume_image_info(path, parent_uuid=self._extract_uuid(parentPath)):
            return self._call_method(self._cowutil.setParent, 'setParent', path, use_parent=False, **kwargs)

    @linstormodifier()
    def force_coalesce(self, path):
        return int(self._call_method(self._cowutil.coalesce, 'coalesce', path, use_parent=True))

    @linstormodifier()
    def force_repair(self, path):
        # The repair can rewrite the footer: the next scan reads the image.
        self._linstor.invalidate_volume_image_info(self._extract_uuid(path))
        return self._call_method(self._cowutil.repair, 'repair', path, use_parent=False)

    @linstormodifier()
    def force_deflate(self, path, newSize, oldSize, zeroize):
        kwargs = {
            'newSize': newSize,
            'oldSize': oldSize,
            'zeroize': zeroize
        }
        return self._call_method('_force_deflate', 'deflate', path, use_parent=False, **kwargs)

    def _force_deflate(self, path, newSize, oldSize, zeroize):
        self.deflate(path, newSize, oldSize, zeroize)

    # --------------------------------------------------------------------------
    # Helpers.
    # --------------------------------------------------------------------------

    def _get_cached_volume_image_info(self, vdi_uuid, include_parent, cached_info):
        # Same check as `complete_only`, done here because `get_info` keeps the
        # partial fields to compare them with the image on a miss.
        if set(cached_info) != LinstorVolumeManager.IMAGE_INFO_FIELDS:
            return None

        image_info = CowImageInfo(vdi_uuid)
        image_info.sizeVirt = cached_info['size_virt']
        image_info.hidden = cached_info['hidden']

        parent_uuid = cached_info['parent_uuid']
        try:
            image_info.path = self._linstor.build_device_path(
                self._linstor.get_volume_name(vdi_uuid)
            )
            # Building the parentPath using `LinstorVolumeManager`
            # also checks that the parent in the cache exists.
            if include_parent and parent_uuid:
                image_info.parentPath = self._linstor.build_device_path(
                    self._linstor.get_volume_name(parent_uuid)
                )
                image_info.parentUuid = parent_uuid
        except LinstorVolumeManagerError as e:
            util.SMlog(f'Error reading info about the parent of {vdi_uuid}, ignoring cached info: {e}')
            return None

        return image_info

    @staticmethod
    def _log_stale_cached_fields(vdi_uuid, cached_fields, image_info, include_parent):
        if image_info.error:
            return
        image_fields = {
            'hidden': image_info.hidden,
            'size_virt': image_info.sizeVirt
        }
        if include_parent:
            image_fields['parent_uuid'] = image_info.parentUuid or ''
        for field, image_value in image_fields.items():
            if field in cached_fields and cached_fields[field] != image_value:
                util.SMlog(
                    f'Stale image info of {vdi_uuid} in the KV store: {field} is '
                    f'{cached_fields[field]!r} in the cache, {image_value!r} in the image'
                )

    def _store_volume_image_info_in_cache(self, vdi_uuid, image_info):
        try:
            self._linstor.set_volume_image_info(
                vdi_uuid,
                hidden=image_info.hidden,
                size_virt=image_info.sizeVirt,
                parent_uuid=image_info.parentUuid or ''
            )
        except Exception as e:
            util.SMlog(f'Failed to store image info of {vdi_uuid} in KV store: {e}')

    @contextlib.contextmanager
    def _updating_volume_image_info(self, path, **values):
        """
        Keep the image info cached in the KV store in sync with an image
        modification: the fields of `values` are invalidated before and
        written after, only if the modification succeeded. A None value is
        not written (unknown, the next scan reads it). `values` is yielded:
        the caller can change its values, not its fields, once the
        modification is done.
        A crash in between leaves invalid entries, so the next `get_info`
        reads the image.
        """

        # We make a dict of fields from `LinstorVolumeManager.IMAGE_INFO_FIELDS` existing or not in `**values`
        field_exists = dict()
        for field in LinstorVolumeManager.IMAGE_INFO_FIELDS:
            field_exists[field] = field in values

        vdi_uuid = self._extract_uuid(path)
        self._linstor.invalidate_volume_image_info(vdi_uuid, **field_exists)

        yield values

        try:
            self._linstor.set_volume_image_info(vdi_uuid, **values)
        except Exception as e:
            # Not fatal: entries are still invalid.
            util.SMlog(f'Failed to update image info of {vdi_uuid} in KV store: {e}')

    def compute_volume_size(self, virtual_size: int) -> int:
        volume_size = virtual_size
        if VdiType.isCowImage(self._vdi_type):
            # All LINSTOR VDIs have the metadata area preallocated for
            # the maximum possible virtual size (for fast online VDI.resize).
            meta_overhead = self._cowutil.calcOverheadEmpty(
                max(virtual_size, self._cowutil.getDefaultPreallocationSizeVirt())
            )
            bitmap_overhead = self._cowutil.calcOverheadBitmap(virtual_size)
            volume_size += meta_overhead + bitmap_overhead
        elif self._vdi_type != VdiType.RAW:
            raise Exception('Invalid image type: {}'.format(self._vdi_type))

        return LinstorVolumeManager.round_up_volume_size(volume_size)

    def _extract_uuid(self, device_path):
        # TODO: Remove new line in the vhdutil module. Not here.
        return self._linstor.get_volume_uuid_from_device_path(
            device_path.rstrip('\n')
        )

    def _get_hosts(self, remote_method, device_path):
        try:
            return self._session.xenapi.host.get_all_records()
        except Exception as e:
            raise xs_errors.XenError(
                'VDIUnavailable',
                opterr='Unable to get host list to run cowutil command `{}` (path={}): {}'
                .format(remote_method, device_path, e)
            )

    # --------------------------------------------------------------------------

    @staticmethod
    def _find_host_ref_from_hostname(hosts, hostname):
        return next((ref for ref, rec in hosts.items() if rec['hostname'] == hostname), None)

    def _raise_openers_exception(self, device_path, e):
        if isinstance(e, util.CommandException):
            e_str = 'cmd: `{}`, code: `{}`, reason: `{}`'.format(e.cmd, e.code, e.reason)
        else:
            e_str = str(e)

        try:
            volume_uuid = self._linstor.get_volume_uuid_from_device_path(
                device_path
            )
            e_wrapper = Exception(
                e_str + ' (openers: {})'.format(
                    self._linstor.get_volume_openers(volume_uuid)
                )
            )
        except Exception as illformed_e:
            e_wrapper = Exception(
                e_str + ' (unable to get openers: {})'.format(illformed_e)
            )
        util.SMlog('raise opener exception: {}'.format(e_wrapper))
        raise e_wrapper  # pylint: disable = E0702

    def _sanitize_local_method(self, local_method):
        if isinstance(local_method, str):
            return getattr(self if local_method.startswith('_') else self._cowutil, local_method)
        return local_method

    def _call_local_method(self, local_method, device_path, *args, **kwargs):
        local_method = self._sanitize_local_method(local_method)

        try:
            def local_call():
                try:
                    return local_method(device_path, *args, **kwargs)
                except util.CommandException as e:
                    if e.code in (errno.EROFS, errno.EMEDIUMTYPE):
                        raise ErofsLinstorCallException(e)
                    if e.code == errno.ENODATA:
                        raise NoDataLinstorCallException(e)
                    if e.code == errno.ENOENT:
                        raise NoPathLinstorCallException(e)
                    raise e  # Continue to retry calls.
            # Retry only locally if it's not a LinstorCallException.
            # ENODATA is retried on blktap2 directly, to handle transient DRBD errors.
            return util.retry(local_call, 5, 2, exceptions=[util.CommandException])
        except util.CommandException as e:
            util.SMlog('failed to execute locally CowUtil (sys {})'.format(e.code))
            raise e

    def _call_local_method_or_fail(self, local_method, device_path, *args, **kwargs):
        try:
            return self._call_local_method(local_method, device_path, *args, **kwargs)
        except ErofsLinstorCallException as e:
            # Volume is locked on a host, find openers.
            self._raise_openers_exception(device_path, e.cmd_err)

    def _call_method(self, local_method, remote_method, device_path, use_parent, *args, **kwargs):
        # Note: `use_parent` exists to know if the COW image parent is used by the local/remote method.
        # Normally in case of failure, if the parent is unused we try to execute the method on
        # another host using the DRBD opener list. In the other case, if the parent is required,
        # we must check where this last one is open instead of the child.

        local_method = self._sanitize_local_method(local_method)

        # A. Try to write locally...
        try:
            return self._call_local_method(local_method, device_path, *args, **kwargs)
        except Exception:
            pass

        util.SMlog('unable to execute `{}` locally, retry using a writable host...'.format(remote_method))

        # B. Execute the command on another host.
        # B.1. Get host list.
        hosts = self._get_hosts(remote_method, device_path)

        # B.2. Prepare remote args.
        remote_args = {
            'devicePath': device_path,
            'groupName': self._linstor.group_name,
            'vdiType': self._vdi_type
        }
        remote_args.update(**kwargs)
        remote_args = {str(key): str(value) for key, value in remote_args.items()}

        volume_uuid = self._linstor.get_volume_uuid_from_device_path(
            device_path
        )
        parent_volume_uuid = None
        if use_parent:
            parent_volume_uuid = self.get_parent(volume_uuid)

        openers_uuid = parent_volume_uuid if use_parent else volume_uuid

        # B.3. Call!
        def remote_call():
            try:
                openers = self._linstor.get_volume_openers(openers_uuid)
            except Exception as e:
                raise xs_errors.XenError(
                    'VDIUnavailable',
                    opterr='Unable to get DRBD openers to run CowUtil command `{}` (path={}): {}'
                    .format(remote_method, device_path, e)
                )

            no_host_found = True
            for hostname, host_openers in openers.items():
                if not host_openers:
                    continue

                host_ref = self._find_host_ref_from_hostname(hosts, hostname)
                if not host_ref:
                    continue

                no_host_found = False
                try:
                    return call_remote_method(self._session, host_ref, remote_method, remote_args)
                except Exception:
                    pass

            if no_host_found:
                try:
                    return local_method(device_path, *args, **kwargs)
                except Exception as e:
                    self._raise_openers_exception(device_path, e)

            raise xs_errors.XenError(
                'VDIUnavailable',
                opterr='No valid host found to run CowUtil command `{}` (path=`{}`, openers=`{}`)'
                .format(remote_method, device_path, openers)
            )
        return util.retry(remote_call, 5, 2)

    def _zeroize(self, path, size):
        if not util.zeroOut(path, size, self._cowutil.getFooterSize()):
            raise xs_errors.XenError(
                'EIO',
                opterr='Failed to zero out COW image footer {}'.format(path)
            )

# Max number of COW images without valid info in the KV store (i.e. images to
# read) for which a scan (SR or GC) loads them in the caller's thread. Above it,
# a `MultiLinstorCowUtil` thread pool is used: each worker opens its own XAPI
# session and builds its own `LinstorVolumeManager`, which costs more than a
# few image reads.
MAX_MISSES_WITHOUT_POOL = 3


class MultiLinstorCowUtil:
    class ExecutorData(threading.local):
        def __init__(self):
            self.clear()

        def clear(self):
            self.session = None
            self.linstor = None
            self.vdi_type_to_cowutil = {}

    def __init__(self, uri, group_name) -> None:
        self._uri = uri
        self._group_name = group_name
        self._loads: List[util.ApiSession] = []
        self._executor_data = self.ExecutorData()

    def __del__(self):
        self._cleanup()

    def run(self, func, user_data_list, max_workers=MULTI_MAX_WORKERS):
        def wrapper(func, user_data):
            if not self._executor_data.session:
                self._init_executor_thread()
            return func(user_data, self)

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="CowUtil") as executor:
            return executor.map(lambda user_data: wrapper(func, user_data), user_data_list)

    def get_local_cowutil(self, vdi_type):
        instance = self._executor_data.vdi_type_to_cowutil.get(vdi_type)
        if not instance:
            instance = LinstorCowUtil(
                self._executor_data.session,
                self._executor_data.linstor,
                vdi_type
            )
            self._executor_data.vdi_type_to_cowutil[vdi_type] = instance
        return instance

    def _init_executor_thread(self):
        api_session = util.ApiSession("SM-linstor-multi-cow-util")
        try:
            linstor = LinstorVolumeManager(
                self._uri,
                self._group_name,
                repair=False,
                logger=util.SMlog
            )
            self._executor_data.linstor = linstor
            self._executor_data.session = api_session.session
        except:
            self._executor_data.clear()
            raise
        self._loads.append(api_session)

    def _cleanup(self):
        for load in self._loads:
            try:
                load.logout()
            except Exception as e:
                util.SMlog(f"Failed to clean load executor: {e}")
        self._loads.clear()
