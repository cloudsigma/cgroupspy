"""Read-only guest inventory. A cgroup name is not proof of a guest UUID."""
from __future__ import absolute_import

import errno
import os
import re
from contextlib import contextmanager

from . import discovery
from .nodes import NodeVM
from .trees import VMTree as LegacyVMTree
from .utils import to_bytes, to_text, validate_child_name
from .v2 import V2Tree

_SCOPE = re.compile(r'^machine-qemu(?:\\x2d|-)([0-9]+)(?:\\x2d|-)(.+)\.scope\Z')
_UNESCAPE = re.compile(br'\\x([0-9a-fA-F]{2})')
_LIBVIRT = re.compile(r'^(?:qemu-([0-9]+)-)?(.+)\.libvirt-qemu\Z')
_INDEX = re.compile(r'^(vcpu|iothread)([0-9]+)\Z')
_GONE = (errno.ENOENT, errno.ENOTDIR, errno.ENODEV, errno.ESTALE)


def _name(node):
    raw = to_text(node.name)
    match = _SCOPE.match(raw)
    if match:
        name = _UNESCAPE.sub(lambda m: bytes(bytearray([int(m.group(1), 16)])),
                             to_bytes(match.group(2)))
        return to_text(name), int(match.group(1))
    match = _LIBVIRT.match(raw)
    if match:
        return match.group(2), int(match.group(1)) if match.group(1) else None
    return raw, None


def _raw_path_selected(raw_path, subtree):
    """Return whether a raw v1 path is the selector or below it by component."""
    path = to_bytes(raw_path).strip(b'/')
    selector = to_bytes(subtree).strip(b'/')
    return path == selector or path.startswith(selector + b'/')


def _identity(node):
    if isinstance(node, NodeVM):
        entries = []
        for native in node.nodes:
            st = os.stat(native.full_path)
            entries.append((native.full_path, st.st_dev, st.st_ino))
        return tuple(sorted(entries))
    fd = node.tree._directory(node._parts)
    try:
        st = os.fstat(fd)
        return st.st_dev, st.st_ino
    finally:
        os.close(fd)


def _guests(tree, version):
    if version == 1:
        for node in tree.walk():
            if isinstance(node, NodeVM):
                yield node, None
        return
    # Do not descend into an identified guest and rediscover its libvirt group.
    pending = [tree.root]
    while pending:
        node = pending.pop()
        try:
            children = node.children
        except OSError as exc:
            if exc.errno in _GONE and node.parent is not None:
                continue
            raise
        name = node.name
        if (_SCOPE.match(name) or _LIBVIRT.match(name) or
                (node.parent is not None and node.parent.name == 'qemu') or
                (name.endswith('.scope') and any(_INDEX.match(n.name) for n in children))):
            yield node, children
        else:
            pending.extend(reversed(children))


@contextmanager
def _connection(enabled):
    conn = None
    if enabled:
        try:
            import libvirt
        except ImportError:
            # Inventory remains usable without the optional binding.
            conn = None
        else:
            try:
                conn = libvirt.openReadOnly('qemu:///system')
            except libvirt.libvirtError:
                # Leave UUIDs unknown rather than guessing or retrying with write access.
                conn = None
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _lookup(conn, name, domain_id):
    if conn is None:
        return None
    import libvirt
    try:
        domain = conn.lookupByID(domain_id) if domain_id is not None else conn.lookupByName(name)
        if domain is None or to_text(domain.name()) != name:
            return None
        found = domain.ID()
        if found < 0 or (domain_id is not None and found != domain_id):
            return None
        return to_text(domain.UUIDString())
    except libvirt.libvirtError:
        return None


class VM(object):
    """Aggregate VM scope and named thread groups, scoped to one inventory generation."""
    def __init__(self, node, version, name=None, uuid=None, children=None):
        self.node = node
        self.version = version
        self.name = to_text(name) if name is not None else _name(node)[0]
        self.raw_path = to_text(node.raw_path if version == 1 else node.path)
        self.uuid = uuid
        self.stale = False
        self._identity = _identity(node)
        if version == 1:
            self.vcpus_by_id = node.vcpus_by_id
            self.iothreads_by_id = node.iothreads_by_id
            self.emulator = node.emulator
        else:
            self.vcpus_by_id = {}
            self.iothreads_by_id = {}
            self.emulator = None
            children = node.children if children is None else children
            self._index(children)
            for child in children:
                if child.name == 'libvirt':
                    self._index(child.children)

    def _index(self, children):
        for child in children:
            if child.name == 'emulator' and self.emulator is None:
                self.emulator = child
            match = _INDEX.match(child.name)
            if match:
                index = self.vcpus_by_id if match.group(1) == 'vcpu' else self.iothreads_by_id
                index.setdefault(int(match.group(2)), child)

    def is_stale(self):
        if not self.stale:
            try:
                self.stale = _identity(self.node) != self._identity
            except (OSError, IOError, ValueError):
                self.stale = True
        return self.stale

    def _current(self):
        if self.is_stale():
            raise RuntimeError('Stale VM cgroup; refresh the inventory before use')

    def snapshot(self, **kwargs):
        self._current()
        from .metrics import snapshot
        return snapshot(self, **kwargs)

    def diagnose(self, interval=None):
        self._current()
        from .diagnostics import diagnose
        return diagnose(self, interval=interval)

    def watch(self, **kwargs):
        self._current()
        from .events import watch
        return watch(self, **kwargs)


class VMTree(object):
    """Discover one namespace-visible hierarchy. Never creates or modifies groups."""
    def __init__(self, root_path=None, version=None, resolver=None,
                 controller_map=None, libvirt_lookup=False, v1_subtree=None):
        if v1_subtree is not None:
            v1_subtree = to_bytes(v1_subtree)
            if v1_subtree.strip() != v1_subtree:
                raise ValueError('Expected a relative v1 subtree without surrounding whitespace')
            for component in v1_subtree.split(b'/'):
                validate_child_name(component)
        self.v1_subtree = v1_subtree
        self.root_path = root_path
        self.version = version
        self.resolver = resolver
        self.libvirt_lookup = libvirt_lookup
        self.controller_map = controller_map
        self.tree = None
        self._vms = ()

    @classmethod
    def discover(cls, root_path=None, version=None, **kwargs):
        return cls(root_path, version, **kwargs).refresh()

    def __enter__(self):
        return self if self.tree is not None else self.refresh()

    def __exit__(self, *args):
        self.close()

    def close(self):
        for vm in self._vms:
            vm.stale = True
        self._vms = ()
        if self.tree is not None and self.version == 2:
            self.tree.close()
        self.tree = None

    @property
    def vms(self):
        return self._vms

    def _select(self):
        root, version = self.root_path, self.version
        if isinstance(version, bool) or version not in (None, 1, 2):
            raise ValueError('version must be 1, 2, or None')
        mapping, groups = self.controller_map, None
        if root is None:
            mounts = discovery.discover()
            selected = [m for m in mounts if version is None or m.version == version]
            if not selected:
                raise OSError(errno.ENODEV, 'No matching cgroup hierarchy')
            version = max(m.version for m in selected)
            mounts = [m for m in selected if m.version == version]
            if version == 2:
                roots = set(m.mountpoint for m in mounts)
                if len(roots) > 1:
                    raise ValueError('Multiple unified mounts; select an explicit root_path')
                root = roots.pop()
            else:
                parents = set(os.path.dirname(m.mountpoint) for m in mounts)
                if len(parents) != 1:
                    raise ValueError('Multiple v1 roots; select an explicit root_path')
                root = parents.pop()
                if mapping is None:
                    mapping = discovery.controller_map(mounts, root)
                groups = sorted(mapping)
                if not groups:
                    raise ValueError('No v1 mounts under selected root')
        root = to_text(root)
        if version is None:
            version = 2 if os.path.exists(os.path.join(root, 'cgroup.controllers')) else 1
        if version == 2:
            if self.v1_subtree is not None:
                raise ValueError('v1_subtree requires a v1 hierarchy')
            return V2Tree(root), version
        return LegacyVMTree(root_path=root, groups=groups, read_only=True, create_missing=False,
                            sub_groups=[self.v1_subtree] if self.v1_subtree is not None else None,
                            controller_map=mapping), version

    def refresh(self):
        tree, version = self._select()
        found = []
        try:
            with _connection(self.libvirt_lookup) as connection:
                for node, children in _guests(tree, version):
                    if (version == 1 and self.v1_subtree is not None and
                            not _raw_path_selected(node.raw_path, self.v1_subtree)):
                        continue
                    try:
                        name, ident = _name(node)
                        vm = VM(node, version, name=name, children=children)
                        uid = self.resolver(name, node) if self.resolver else None
                        if uid is None:
                            uid = _lookup(connection, name, ident)
                        vm.uuid = to_text(uid) if uid is not None else None
                        if _identity(node) == vm._identity:
                            found.append(vm)
                    except (OSError, IOError) as exc:
                        if exc.errno not in _GONE:
                            raise
        except Exception:
            if version == 2:
                tree.close()
            raise
        self.close()
        self.version, self.tree, self._vms = version, tree, tuple(found)
        return self

    def get_vm_nodes(self, name):
        key = to_text(name)
        return [v for v in self._vms if key in (v.name, v.raw_path, v.uuid)]

    def get_vm_node(self, name):
        matches = self.get_vm_nodes(name)
        if len(matches) > 1:
            raise ValueError('Ambiguous VM identity: {} matches'.format(len(matches)))
        return matches[0] if matches else None
