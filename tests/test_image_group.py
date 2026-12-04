"""Image files take the caller's own group before the ns engine uses them as a lower layer.

The keeper maps one host gid, the caller's primary group, into the sandbox. Overlay
copies a file up with the lower file's group. When that group is not mapped (an image
store in a setgid folder gives every file the folder's group), the copy fails with
EOVERFLOW, and so does the first write to /etc, /tmp or any other image folder.
Seen on the UB CCR cluster, where /projects/... folders are setgid.
"""

import os
import stat
from pathlib import Path

import pytest

from xcodon_runtime import engine_ns
from xcodon_runtime.engine_ns import NsEngine


def _other_group() -> int:
    other = [g for g in os.getgroups() if g != os.getgid()]
    if not other:
        pytest.skip("the test user belongs to no group besides the primary one")
    return other[0]


def _tree(root: Path, gid: int) -> list[Path]:
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "os-release").write_text("ID=test\n")
    (root / "bin").mkdir()
    tool = root / "bin" / "tool"
    tool.write_text("#!/bin/sh\n")
    (root / "bin" / "link").symlink_to("tool")
    paths = [root, root / "etc", root / "etc" / "os-release", root / "bin", tool, root / "bin" / "link"]
    for p in paths:
        os.lchown(p, -1, gid)
    tool.chmod(0o4755)  # after the chown, which clears it
    return paths


def test_image_files_take_the_callers_group(tmp_path):
    other = _other_group()
    paths = _tree(tmp_path / "rootfs", other)
    changed = engine_ns.own_image_group(tmp_path / "rootfs")
    assert changed == len(paths)
    assert {os.lstat(p).st_gid for p in paths} == {os.getgid()}
    # chown clears the setuid bit of a file; the image keeps its modes.
    assert stat.S_IMODE(os.stat(tmp_path / "rootfs" / "bin" / "tool").st_mode) == 0o4755


def test_an_image_already_in_the_callers_group_is_not_walked(tmp_path):
    """The rootfs folder changes group last, so its group says the walk is done."""
    other = _other_group()
    _tree(tmp_path / "rootfs", other)
    os.lchown(tmp_path / "rootfs", -1, os.getgid())
    assert engine_ns.own_image_group(tmp_path / "rootfs") == 0
    assert os.lstat(tmp_path / "rootfs" / "etc").st_gid == other


@pytest.mark.ns
def test_a_container_starts_on_an_image_with_an_unmapped_group(home, busybox_rootfs):
    from tests.test_engine_ns import make_container, sh

    other = _other_group()
    for dirpath, dirnames, filenames in os.walk(busybox_rootfs):
        for name in dirnames + filenames:
            os.lchown(os.path.join(dirpath, name), -1, other)
    os.lchown(busybox_rootfs, -1, other)
    assert not (busybox_rootfs / "etc" / "hosts").exists()  # the keeper must create it

    engine = NsEngine()
    c = make_container(home, busybox_rootfs)
    engine.start(c)
    try:
        r = sh(engine, c, "head -1 /etc/hosts >/dev/null && touch /etc/new && mkdir /tmp/new && echo ok")
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "ok"
    finally:
        engine.stop(c)
