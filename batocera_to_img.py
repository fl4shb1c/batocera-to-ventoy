#!/usr/bin/env python3
"""
Batocera to Ventoy Image Builder
================================
Turns a Batocera USB drive into one bootable .img file for a Ventoy
multiboot drive. Saves are kept inside the image (persistence), and you
choose which systems to include so the image stays small.

How to start it:
  * Double-click it (on GNOME: right-click > Run as a Program), or
  * run:  python3 batocera_to_img.py

It opens in your web browser. For a text-only version:
  python3 batocera_to_img.py --terminal

Your Batocera drive is only read, never changed. Needs Python 3.6+ and
standard Linux disk tools (it checks for them and offers to install any
that are missing).

Licence: GNU General Public License v3.0 or later (GPL-3.0-or-later).
You may use, change and share this program. If you share it or a changed
version, it must stay under the same licence, with its source code. See the
LICENSE file or https://www.gnu.org/licenses/gpl-3.0.html

This program was written with AI assistance. See README.md for details.
"""
# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import collections
import copy
import glob
import json
import os
import posixpath
import pwd
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import xml.etree.ElementTree as ET

if sys.version_info < (3, 6):
    sys.exit("This program needs Python 3.6 or newer.")

APP = "Batocera to Ventoy Image Builder"
VERSION = "0.1"
SCRIPT = os.path.realpath(__file__)
os.environ["PATH"] = os.environ.get("PATH", "") + ":/usr/sbin:/sbin:/usr/bin:/bin"
GIB = 1024 ** 3
MIB = 1024 ** 2

# Folders outside roms holding one subfolder per system (bezels) are found on each drive from
# its batocera.conf: see find_bezel_folders. A system's subfolder is only copied if that
# system is included.
BEZEL_KEY = re.compile(r'^([A-Za-z0-9_+-]+)(?:\[".*"\])?\.bezel$')

USER_FOLDERS = ("saves", "screenshots", "recordings")
HEAVY = ("ps3", "ps4", "switch", "wiiu", "xbox360", "windows", "pc")
MEDIUM = ("ps2", "gamecube", "wii", "psp", "3ds", "psvita", "xbox", "dreamcast", "saturn", "naomi2")
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".mp4", ".mkv", ".avi",
             ".webm", ".mov", ".pdf", ".cbz", ".txt"}
MEDIA_DIRS = {"images", "videos", "manuals", "media", "downloaded_images", "downloaded_media", "downloaded_videos",
              "downloaded_manuals", "snap", "snaps", "marquees", "wheels", "boxart", "covers",
              "screenshots", "titles", "fanart", "maps", "bezels"}
# Systems whose games use a file type that's otherwise artwork. A PICO-8 cart is a .png:
# it's a game unless it's in a media folder such as downloaded_images.
ROM_MEDIA_EXT = {"pico8": {".png"}}
ARCADE = {"mame", "fbneo", "neogeo", "naomi", "naomi2", "atomiswave", "cps1", "cps2", "cps3",
          "model2", "model3", "hikaru", "triforce", "chihiro", "arcade", "daphne"}
ARCADE_BIOS = ("neogeo", "pgm", "naomi", "naomi2", "awbios", "hod2bios", "isgsm", "skns", "stvbios",
               "qsound", "qsound_hle", "decocass", "cpzn1", "cpzn2", "coh1000c", "coh1001l",
               "coh1002e", "coh1002m", "coh1002v", "coh3002c", "f355bios", "f355dlx", "airlbios",
               "hikaru", "triforce", "chihiro", "segasp", "mvsc2u", "nmk004", "ym2608", "namcos22",
               "bubsys", "cchip", "megaplay", "megatech", "nss", "playch10", "kof2000n",
               "acpsx", "cvs", "konamigx", "taitofx1", "taitotz", "tps", "taitogn", "sys246", "sys256")
GPT_LINUX = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
ARCADE_WARNING = (
    "MAME and FinalBurn Neo ROM sets come as non-merged, split or merged sets. In split and merged "
    "sets a game can depend on other ROM files: a clone (e.g. sf2ce) needs its parent (sf2.zip), and "
    "many games need a BIOS or device file (e.g. neogeo.zip). That can't be worked out reliably from "
    "the files alone. This tool adds the BIOS files beside the game (known names, and archives with no "
    "gamelist entry, which is how BIOS files usually appear) and any file whose name looks like the "
    "parent (sf2 for sf2ce), but a game may still not start if something it needs is left out. Non-merged "
    "sets are self-contained and aren't affected. If an arcade game won't start, include its whole "
    "system instead.")


class Fail(Exception):
    """An error to show to the user."""


class Cancelled(Exception):
    pass


def run(cmd, check=True, input_text=None):
    env = dict(os.environ, LC_ALL="C")
    p = subprocess.run(cmd, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, env=env)
    if check and p.returncode != 0:
        raise Fail("This command failed: {}\n{}".format(" ".join(cmd), (p.stderr or p.stdout).strip()))
    return p


def out(cmd):
    return run(cmd).stdout.strip()


def hs(n):
    n = float(n or 0)
    if n >= GIB:
        return "{:.1f} GB".format(n / GIB)
    if n >= MIB:
        return "{:.1f} MB".format(n / MIB)
    if 0 < n < 1024:
        return "<1 KB"
    return "{:.0f} KB".format(n / 1024)


def real_user():
    """The person running this, even under sudo, doas or pkexec."""
    name = os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")
    if name:
        try:
            return pwd.getpwnam(name)
        except KeyError:
            pass
    uid = os.environ.get("PKEXEC_UID")
    if uid and uid.isdigit():
        try:
            return pwd.getpwuid(int(uid))
        except KeyError:
            pass
    return pwd.getpwuid(os.getuid())


def expand_path(text):
    text = (text or "").strip().strip("'\"")
    if text.startswith("file://"):
        text = text[7:]
    if text.startswith("~"):
        text = real_user().pw_dir + text[1:]
    return os.path.abspath(text) if text else ""


def distro_name():
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


# ======================================================================
# Dependencies
# ======================================================================
UTIL_LINUX = ["lsblk", "blkid", "findmnt", "sfdisk", "losetup", "mount", "umount"]
E2FS = ["mkfs.ext4", "dumpe2fs", "e2fsck", "resize2fs"]
REQUIRED = UTIL_LINUX + E2FS + ["rsync"]
MANAGERS = [("apt", "apt-get"), ("dnf", "dnf"), ("zypper", "zypper"), ("pacman", "pacman"),
            ("apk", "apk"), ("xbps", "xbps-install"), ("eopkg", "eopkg"), ("emerge", "emerge"),
            ("yum", "yum")]


def package_for(tool, mgr):
    if tool == "rsync":
        return "net-misc/rsync" if mgr == "emerge" else "rsync"
    if tool in E2FS:
        if mgr == "emerge":
            return "sys-fs/e2fsprogs"
        if mgr == "apk" and tool in ("dumpe2fs", "resize2fs"):
            return "e2fsprogs-extra"
        return "e2fsprogs"
    if mgr == "apt":
        return {"sfdisk": "fdisk", "losetup": "mount", "mount": "mount", "umount": "mount"}.get(tool, "util-linux")
    if mgr == "apk":
        return {"mount": "util-linux-misc", "umount": "util-linux-misc"}.get(tool, tool)
    if mgr == "emerge":
        return "sys-apps/util-linux"
    return "util-linux"


def missing_tools():
    return [t for t in REQUIRED if not shutil.which(t)]


def install_plan(missing):
    """Returns (list of commands, note) to install the missing tools, or (None, advice)."""
    if not missing:
        return [], ""
    if os.path.exists("/etc/NIXOS"):
        return None, ('On NixOS, start this inside a shell with the tools: '
                      'nix-shell -p util-linux e2fsprogs rsync --run "python3 {}"'.format(SCRIPT))
    mgr = next((name for name, cmd in MANAGERS if shutil.which(cmd)), None)
    if not mgr:
        return None, "Install util-linux, e2fsprogs and rsync with your package manager, then start this again."
    pkgs = sorted(set(package_for(t, mgr) for t in missing))
    if os.path.exists("/run/ostree-booted"):
        return [["rpm-ostree", "install", "--apply-live", "-y"] + pkgs], \
            "Your system is image-based (e.g. Silverblue or Bazzite). If asked to, reboot and start this again."
    cmds = {
        "apt": [["apt-get", "update"], ["apt-get", "install", "-y"] + pkgs],
        "dnf": [["dnf", "install", "-y"] + pkgs],
        "yum": [["yum", "install", "-y"] + pkgs],
        "zypper": [["zypper", "--non-interactive", "install"] + pkgs],
        "pacman": [["pacman", "-S", "--needed", "--noconfirm"] + pkgs],
        "apk": [["apk", "add"] + pkgs],
        "xbps": [["xbps-install", "-Sy"] + pkgs],
        "eopkg": [["eopkg", "install", "-y"] + pkgs],
        "emerge": [["emerge", "--noreplace"] + pkgs],
    }[mgr]
    note = "If pacman can't find a package, update first with: pacman -Syu" if mgr == "pacman" else ""
    return cmds, note


def elevate_prefix(gui):
    """Command prefix that runs something as root, asking for a password the right way."""
    if os.geteuid() == 0:
        return []
    if gui:
        if shutil.which("pkexec"):
            return ["pkexec"]
        raise Fail("Can't ask for your password in graphical mode (pkexec is missing). "
                   "Start this in a terminal instead: python3 {} --terminal".format(SCRIPT))
    for tool in ("sudo", "doas"):
        if shutil.which(tool):
            return [tool]
    raise Fail("Neither sudo nor doas was found. Run this as root.")


def run_install(cmds, gui):
    """Run package-manager commands as root. Returns True on success."""
    prefix = elevate_prefix(gui)
    if gui and prefix:
        line = " && ".join(" ".join(shlex_quote(a) for a in c) for c in cmds)
        return subprocess.call(prefix + ["/bin/sh", "-c", line]) == 0
    for c in cmds:
        if subprocess.call(prefix + c) != 0:
            return False
    return True


def shlex_quote(s):
    if re.match(r"^[\w@%+=:,./-]+$", s):
        return s
    return "'" + s.replace("'", "'\"'\"'") + "'"


# ======================================================================
# Drives and sources
# ======================================================================
def sysfs(node, attr):
    try:
        with open("/sys/class/block/{}/{}".format(os.path.basename(node), attr)) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def lsblk_tree():
    cols = "NAME,SIZE,TYPE,LABEL,MODEL,TRAN,FSTYPE,MOUNTPOINT"
    data = json.loads(out(["lsblk", "-J", "-b", "-p", "-o", cols]))
    return data.get("blockdevices", [])


def disk_of(node):
    r = run(["lsblk", "-n", "-p", "-o", "PKNAME", node], check=False)
    parent = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
    return parent or node


def storage_of(path):
    """What kind of drive a file is on: {usb, model, fstype}. USB covers sticks and other removable drives."""
    res = {"usb": False, "model": "", "fstype": ""}
    m = run(["findmnt", "-n", "-o", "SOURCE,FSTYPE", "--target", path], check=False).stdout.split()
    if len(m) < 2 or not m[0].startswith("/dev/"):
        return res
    res["fstype"] = m[1]
    disk = disk_of(m[0].split("[")[0])
    for cols in ("TRAN,RM,HOTPLUG,MODEL", "TRAN,RM,MODEL"):  # HOTPLUG is missing from old lsblk
        r = run(["lsblk", "-J", "-d", "-o", cols, disk], check=False)
        if r.returncode == 0:
            try:
                d = (json.loads(r.stdout).get("blockdevices") or [{}])[0]
            except ValueError:
                break
            flag = lambda v: str(v).lower() in ("1", "true")
            res["usb"] = (d.get("tran") or "").lower() == "usb" or flag(d.get("rm")) or flag(d.get("hotplug"))
            res["model"] = (d.get("model") or "").strip()
            break
    return res


def detect_drives():
    drives = []
    for d in lsblk_tree():
        if d.get("type") not in ("disk", "loop"):
            continue
        parts = {}
        for p in d.get("children") or []:
            label = (p.get("label") or "").strip()
            if label in ("BATOCERA", "SHARE") and label not in parts:
                parts[label] = p
        if len(parts) < 2:
            continue
        b, s = parts["BATOCERA"], parts["SHARE"]
        drives.append({
            "disk": d["name"], "size": int(d.get("size") or 0),
            "model": (d.get("model") or "").strip() or ("Disk image" if d.get("type") == "loop" else "Unknown model"),
            "tran": (d.get("tran") or "").upper(),
            "boot": b["name"], "boot_mount": b.get("mountpoint"),
            "share": s["name"], "share_mount": s.get("mountpoint"), "share_fstype": s.get("fstype") or "",
        })
    return drives


def mounted_partitions():
    """Mounted partitions, for picking BATOCERA/SHARE by hand."""
    res = []

    def walk(items):
        for p in items:
            mp = p.get("mountpoint")
            if mp and p.get("type") == "part" and not mp.startswith("[") and mp not in ("/", "/boot", "/boot/efi"):
                res.append({"node": p["name"], "label": p.get("label") or "", "fstype": p.get("fstype") or "",
                            "mount": mp, "size": hs(int(p.get("size") or 0))})
            walk(p.get("children") or [])
    walk(lsblk_tree())
    return res


class Source:
    """Where the BATOCERA system and the SHARE data come from."""

    def __init__(self):
        self.kind = "disk"          # disk | image
        self.boot_path = None       # whole disk (/dev/sda) or image file
        self.boot_part = None       # /dev/sda1 (None for images)
        self.boot_start = 0         # sectors
        self.boot_size = 0
        self.share_kind = "dev"     # dev | dir | image
        self.share_dev = None
        self.share_offset = 0       # bytes (image)
        self.share_bytes = 0
        self.share_dir = None       # readable folder for scanning
        self.share_fstype = ""
        self.share_orig_start = None  # sectors, if SHARE is on the same disk
        self.boot_dir = None        # where BATOCERA is mounted, if it is
        self.label = ""

    @property
    def boot_end(self):
        return self.boot_start + self.boot_size

    def share_start(self):
        if self.share_orig_start and self.share_orig_start >= self.boot_end:
            return self.share_orig_start
        return -(-self.boot_end // 2048) * 2048  # next 1 MiB boundary

    def boot_bytes(self):
        return self.share_start() * 512

    def worker_spec(self):
        return {"boot": {"path": self.boot_path, "part": self.boot_part, "start": self.boot_start,
                         "size": self.boot_size, "kind": self.kind},
                "share": {"kind": self.share_kind, "dev": self.share_dev, "path": self.share_dir,
                          "offset": self.share_offset, "bytes": self.share_bytes, "fstype": self.share_fstype}}


def check_sector_size(disk):
    if disk.startswith("/dev/"):
        try:
            with open("/sys/block/{}/queue/logical_block_size".format(os.path.basename(disk))) as f:
                size = int(f.read())
        except (OSError, ValueError):
            return
        if size != 512:
            raise Fail("{} uses {}-byte sectors. Only 512-byte sectors are supported.".format(disk, size))


def source_from_drive(d):
    s = Source()
    s.boot_path, s.boot_part = d["disk"], d["boot"]
    s.boot_start, s.boot_size = sysfs(d["boot"], "start"), sysfs(d["boot"], "size")
    if s.boot_start is None or not s.boot_size:
        raise Fail("Couldn't read the partition layout of " + d["disk"])
    s.share_kind, s.share_dev = "dev", d["share"]
    s.share_fstype = d.get("share_fstype") or ""
    s.share_orig_start = sysfs(d["share"], "start")
    s.share_dir = d.get("share_mount")
    s.boot_dir = d.get("boot_mount")
    s.label = "{} ({}, {})".format(d["disk"], d["model"], hs(d["size"]))
    check_sector_size(s.boot_path)
    return s


def source_from_paths(boot_path, share_path):
    boot_path, share_path = expand_path(boot_path), expand_path(share_path)
    if not os.path.isdir(boot_path):
        raise Fail("The BATOCERA location doesn't exist: " + (boot_path or "(empty)"))
    if not os.path.isdir(share_path):
        raise Fail("The SHARE location doesn't exist: " + (share_path or "(empty)"))
    if not os.path.isdir(os.path.join(share_path, "roms")):
        raise Fail("There's no roms folder in {}. Choose the SHARE folder itself.".format(share_path))
    bdev = out(["findmnt", "-n", "-o", "SOURCE", "-T", boot_path]).split("[")[0]
    btarget = out(["findmnt", "-n", "-o", "TARGET", "-T", boot_path])
    if not bdev.startswith("/dev/") or sysfs(bdev, "start") is None:
        raise Fail("The BATOCERA location must be the mounted BATOCERA partition of a drive.")
    if not (os.path.exists(os.path.join(btarget, "batocera-boot.conf")) or
            os.path.isdir(os.path.join(btarget, "boot"))):
        raise Fail("{} doesn't look like a BATOCERA partition (no batocera-boot.conf).".format(btarget))
    s = Source()
    s.boot_part = bdev
    s.boot_path = disk_of(bdev)
    s.boot_start, s.boot_size = sysfs(bdev, "start"), sysfs(bdev, "size")
    sdev = out(["findmnt", "-n", "-o", "SOURCE", "-T", share_path]).split("[")[0]
    starget = out(["findmnt", "-n", "-o", "TARGET", "-T", share_path])
    s.share_fstype = out(["findmnt", "-n", "-o", "FSTYPE", "-T", share_path])
    if sdev == bdev:
        raise Fail("SHARE can't be inside the BATOCERA partition.")
    if sdev.startswith("/dev/") and os.path.realpath(starget) == os.path.realpath(share_path) \
            and sysfs(sdev, "start") is not None:
        s.share_kind, s.share_dev = "dev", sdev       # a whole SHARE partition
        if disk_of(sdev) == s.boot_path:
            s.share_orig_start = sysfs(sdev, "start")
    else:
        s.share_kind = "dir"                            # a SHARE folder, read in place
    s.share_dir = share_path
    s.boot_dir = btarget
    s.label = "BATOCERA {} + SHARE {}".format(btarget, share_path)
    check_sector_size(s.boot_path)
    return s


def parse_dump(text):
    parts = []
    for line in text.splitlines():
        m = re.match(r"^(.*?)\s*:\s*(start=.*)$", line)  # the name is the image's path, which may have spaces
        if m:
            st = re.search(r"start=\s*(\d+)", m.group(2))
            sz = re.search(r"size=\s*(\d+)", m.group(2))
            parts.append({"node": m.group(1), "line": line, "start": int(st.group(1)),
                          "size": int(sz.group(1)) if sz else 0})
    return parts


def source_from_image(path, mounts):
    """Advanced: read from a Batocera .img file (needs root)."""
    path = expand_path(path)
    if not os.path.isfile(path):
        raise Fail("Image not found: " + path)
    if os.geteuid() != 0:
        raise Fail("Reading from an image file needs root. Run with sudo and --terminal.")
    parts = parse_dump(out(["sfdisk", "-d", path]))
    boot = share = None
    for p in parts:
        r = run(["blkid", "-p", "-O", str(p["start"] * 512), "-s", "LABEL", "-o", "value", path], check=False)
        label = r.stdout.strip()
        if label == "BATOCERA" and not boot:
            boot = p
        elif label == "SHARE" and not share:
            share = p
    if not boot or not share:
        raise Fail("Couldn't find BATOCERA and SHARE partitions in " + path)
    s = Source()
    s.kind, s.boot_path = "image", path
    s.boot_start, s.boot_size = boot["start"], boot["size"]
    s.share_kind, s.share_offset, s.share_bytes = "image", share["start"] * 512, share["size"] * 512
    s.share_orig_start = share["start"]
    s.share_fstype = run(["blkid", "-p", "-O", str(s.share_offset), "-s", "TYPE", "-o", "value", path],
                         check=False).stdout.strip()
    dev = mounts.loop(path, s.share_offset, s.share_bytes, readonly=True)
    target = mounts.tempdir()
    mounts.mount(dev, target, readonly=True)
    s.share_dir = target
    s.label = path
    return s


def ensure_share_dir(src, mounts):
    """Make sure SHARE is mounted somewhere we can read it."""
    if src.share_dir and os.path.isdir(os.path.join(src.share_dir, "roms")):
        return
    if src.share_kind == "dev":
        mp = run(["findmnt", "-rn", "-o", "TARGET", "-S", src.share_dev], check=False).stdout.split()
        if mp:
            src.share_dir = mp[0]
        elif shutil.which("udisksctl") and os.geteuid() != 0:
            r = run(["udisksctl", "mount", "-b", src.share_dev, "--no-user-interaction"], check=False)
            m = re.search(r" at (.+?)\.?$", r.stdout.strip())
            if r.returncode == 0 and m:
                src.share_dir = m.group(1)
        elif os.geteuid() == 0:
            target = mounts.tempdir()
            mounts.mount(src.share_dev, target, readonly=True)
            src.share_dir = target
    if not src.share_dir or not os.path.isdir(src.share_dir):
        raise Fail("The SHARE partition isn't mounted. Open it in your file manager, then try again.")
    if not os.path.isdir(os.path.join(src.share_dir, "roms")):
        raise Fail("There's no roms folder on SHARE ({}).".format(src.share_dir))


class DesktopHide:
    """Keeps the loop devices this app attaches out of the desktop's device lists (Plasma's Disks & Devices,
    file managers, GNOME Disks), so they aren't mistaken for real drives or opened while being written.

    udisks, which those lists come from, leaves out devices marked UDISKS_IGNORE. A temporary udev rule marks
    only this app's loop devices: by the image file they show (set before attaching, so they never appear) and
    by device name. The rules are in /run, removed when the device is detached, and gone after a restart anyway.
    It's best-effort: without udev nothing changes, and the build works the same."""

    DIR = "/run/udev/rules.d"
    lock = threading.Lock()
    lines = {}  # key (image path or loop device) -> rule line
    MARK = 'ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0", ENV{UDISKS_SYSTEM}="1"'

    @classmethod
    def file(cls):
        return os.path.join(cls.DIR, "90-batocera-to-ventoy-{}.rules".format(os.getpid()))

    @classmethod
    def available(cls):
        return os.geteuid() == 0 and shutil.which("udevadm") is not None and os.path.isdir("/run/udev")

    tidied = False

    @classmethod
    def tidy(cls):
        """Remove rule files left by runs of this app that ended without cleaning up (a crash or power cut)."""
        cls.tidied = True
        for p in glob.glob(os.path.join(cls.DIR, "90-batocera-to-ventoy-*.rules")):
            pid = p.rsplit("-", 1)[-1][:-len(".rules")]
            if pid.isdigit() and int(pid) != os.getpid() and not os.path.exists("/proc/" + pid):
                try:
                    os.remove(p)
                except OSError:
                    pass

    @classmethod
    def write(cls):
        if not cls.tidied:
            cls.tidy()
        try:
            if cls.lines:
                os.makedirs(cls.DIR, exist_ok=True)
                tmp = cls.file() + ".tmp"
                with open(tmp, "w") as f:
                    f.write("# Batocera to Ventoy: its temporary loop devices, hidden from the desktop while it works\n")
                    f.write("".join(l + "\n" for l in cls.lines.values()))
                os.replace(tmp, cls.file())
            elif os.path.exists(cls.file()):
                os.remove(cls.file())
        except OSError:
            return False
        run(["udevadm", "control", "--reload"], check=False)
        return True

    @classmethod
    def before(cls, path):
        """Before attaching: a rule for the image file. False if the path can't be matched safely."""
        real = os.path.realpath(path)
        if not cls.available() or any(c in real for c in '*?[]|"\\\n'):
            return False
        with cls.lock:
            cls.lines[path] = 'SUBSYSTEM=="block", KERNEL=="loop*", ATTR{{loop/backing_file}}=="{}", {}'.format(real, cls.MARK)
            return cls.write()

    @classmethod
    def after(cls, path, dev, early):
        """After attaching: a rule for the device too, and make udev apply it if the file rule couldn't."""
        if not cls.available():
            return
        with cls.lock:
            cls.lines.pop(path, None)
            cls.lines[dev] = 'SUBSYSTEM=="block", KERNEL=="{}", {}'.format(os.path.basename(dev), cls.MARK)
            cls.write()
        if not early:
            run(["udevadm", "trigger", "--action=change", dev], check=False)

    @classmethod
    def forget(cls, key):
        if not cls.available():
            return
        with cls.lock:
            if cls.lines.pop(key, None) is not None:
                cls.write()


class Mounts:
    """Tracks loop devices, mounts and an unfinished image, for cleanup."""

    def __init__(self):
        self.mounted, self.loops, self.dirs = [], [], []
        self.partial = None

    def tempdir(self):
        d = tempfile.mkdtemp(prefix="batocera-")
        self.dirs.append(d)
        return d

    def loop(self, path, offset, size, readonly):
        """Attach part of an image file as a loop device: a temporary, virtual device that only exists while
        the image is being worked on. Nothing changes on the drive the image is saved on. It's hidden from the
        desktop's device lists while attached (see DesktopHide)."""
        cmd = ["losetup", "-f", "--show", "--offset", str(offset), "--sizelimit", str(size)]
        if readonly:
            cmd.append("-r")
        early = DesktopHide.before(path)
        try:
            dev = out(cmd + [path])
        except Fail:
            DesktopHide.forget(path)
            raise
        DesktopHide.after(path, dev, early)
        self.loops.append(dev)
        return dev

    def unloop(self, dev):
        run(["losetup", "-d", dev], check=False)
        DesktopHide.forget(dev)
        if dev in self.loops:
            self.loops.remove(dev)

    def mount(self, dev, target, readonly):
        run(["mount", "-o", "ro" if readonly else "rw", dev, target])
        self.mounted.append(target)

    def umount(self, target):
        run(["umount", target])
        self.mounted.remove(target)

    def cleanup(self):
        for m in reversed(self.mounted):
            if run(["umount", m], check=False).returncode != 0:
                run(["umount", "-l", m], check=False)
        self.mounted = []
        for l in reversed(self.loops):
            run(["losetup", "-d", l], check=False)
            DesktopHide.forget(l)
        self.loops = []
        for d in self.dirs:
            try:
                os.rmdir(d)
            except OSError:
                pass
        self.dirs = []
        if self.partial and os.path.exists(self.partial):
            os.remove(self.partial)
            self.partial = None
            return True
        return False


# ======================================================================
# Scanning SHARE
# ======================================================================
def read_conf(path):
    """key=value settings from a Batocera config file, comments skipped. None if it can't be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    conf = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            conf[k.strip()] = v.strip()
    return conf


def read_batocera_conf(share_dir):
    """Settings from SHARE's system/batocera.conf: {key: value}, comments skipped."""
    return read_conf(os.path.join(share_dir, "system", "batocera.conf")) or {}


def batocera_version(share_dir):
    """The Batocera version that last ran from this SHARE (system/data.version, e.g. '43.1')."""
    try:
        with open(os.path.join(share_dir, "system", "data.version"), encoding="utf-8", errors="replace") as f:
            words = f.read().split()
        return words[0] if words and re.match(r"^[0-9][0-9A-Za-z.\-]*$", words[0]) else None
    except OSError:
        return None


def find_bezel_folders(share_dir, systems):
    """Folders holding one subfolder of bezels per system, so each system's bezels can follow it.

    The decoration sets come from batocera.conf: global.bezel=<set>, <system>.bezel=<set> and
    per-game choices like snes["Game.zip"].bezel=<set>. Each set is a folder in decorations/.
    Batocera keeps a set's bezels for specific games in <set>/games/<system>/ (see
    wiki.batocera.org/decoration); a set that isn't laid out that way is searched for the first
    folder named after a game system, whose parent then holds them all. Sets on the drive that
    batocera.conf doesn't mention (yet) are included if they use the standard games/ layout.
    Returns (folders relative to SHARE, details for showing what was found)."""
    deco = os.path.join(share_dir, "decorations")
    lower = set(x.lower() for x in systems)
    chosen = {}
    for k, v in read_batocera_conf(share_dir).items():
        m = BEZEL_KEY.match(k)
        if m and v and v.lower() not in ("none", "auto") and "/" not in v and v not in (".", ".."):
            chosen.setdefault(v, set()).add(m.group(1))
    try:
        on_drive = sorted(n for n in os.listdir(deco) if os.path.isdir(os.path.join(deco, n, "games")))
    except OSError:
        on_drive = []
    folders, info = [], []
    for name in sorted(set(chosen) | set(on_drive), key=str.lower):
        base = os.path.join(deco, name)
        entry = {"set": name, "chosen_for": sorted(chosen.get(name, ())), "folder": None, "systems": []}
        info.append(entry)
        if not os.path.isdir(base) or os.path.islink(base):
            continue  # a built-in set, not stored on the drive
        found = None
        games = os.path.join(base, "games")
        if os.path.isdir(games) and not os.path.islink(games):
            found = games
        else:
            level = [base]
            for _ in range(4):  # breadth first: the shallowest folder named after a system
                nxt = []
                for q in level:
                    try:
                        subs = sorted((e for e in os.scandir(q) if e.is_dir(follow_symlinks=False)), key=lambda e: e.name)
                    except OSError:
                        continue
                    if any(e.name.lower() in lower for e in subs):
                        found = q
                        break
                    nxt += [e.path for e in subs]
                if found or not nxt:
                    break
                level = nxt
        if found:
            rel = os.path.relpath(found, share_dir).replace(os.sep, "/")
            entry["folder"] = rel
            try:
                entry["systems"] = sorted(n for n in os.listdir(found) if os.path.isdir(os.path.join(found, n))
                                          and (rel.endswith("/games") or n.lower() in lower))
            except OSError:
                pass
            if rel not in folders:
                folders.append(rel)
    return folders, info


def per_system(scan):
    return scan.get("per_system", ())


def bezel_summary(scan):
    """One line on the bezel folders found, e.g. for the terminal."""
    found = [b for b in scan.get("bezel_info", []) if b.get("folder")]
    if not found:
        return "No per-system bezel folders were found in decorations."
    return "Per-system bezels: " + "; ".join("{} ({}{})".format(
        b["folder"], ", ".join(b["systems"][:6]) + (" and more" if len(b["systems"]) > 6 else ""),
        "; chosen in batocera.conf for " + ", ".join(b["chosen_for"]) if b["chosen_for"] else "") for b in found) + "."


def is_system_sub(folder, name, systems_lower):
    """In a per-system folder, which subfolders belong to a game system: in Batocera's standard
    games/ folder all of them do; in one found by searching, only those named after a system."""
    return folder.endswith("/games") or name.lower() in systems_lower


def scan_share(root, progress=None):
    """Measure SHARE: everything outside roms, and each ROM folder separately."""
    try:
        systems = [n for n in os.listdir(os.path.join(root, "roms")) if os.path.isdir(os.path.join(root, "roms", n))]
    except OSError:
        systems = []
    folders, bezel_info = find_bezel_folders(root, systems)
    lower = set(x.lower() for x in systems)
    s = {"other_bytes": 0, "other_count": 0, "user_bytes": 0, "rootfile_bytes": 0, "rootfile_count": 0,
         "roms": {}, "extras": {d: {} for d in folders}, "saves": {}, "save_bytes": {}, "_idx": {},
         "per_system": folders, "bezel_info": bezel_info, "batocera": batocera_version(root), "root": root,
         "unreadable": []}
    extra_parts = [(d, d.split("/")) for d in folders]
    seen = [0]

    def unreadable(path, err):
        if len(s["unreadable"]) < 500:
            s["unreadable"].append([os.path.relpath(path, root), getattr(err, "strerror", None) or str(err)])

    def rom(name):
        return s["roms"].setdefault(name, {"bytes": 0, "files": 0, "dirs": 0, "games": 0,
                                           "index": {}, "dirset": set()})

    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: unreadable(e.filename or root, e)):
        rel = os.path.relpath(dirpath, root)
        parts = [] if rel == "." else rel.split(os.sep)
        if not parts and "lost+found" in dirnames:
            dirnames.remove("lost+found")
        real_dirs = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        entries = [(n, False) for n in filenames + [d for d in dirnames if d not in real_dirs]]
        entries += [(d, True) for d in real_dirs]
        dirnames[:] = real_dirs
        for name, is_dir in entries:
            seen[0] += 1
            p = parts + [name]
            size = 0
            if not is_dir:
                try:
                    size = os.lstat(os.path.join(dirpath, name)).st_size
                except OSError as e:
                    unreadable(os.path.join(dirpath, name), e)
            extra = next(((d, dp) for d, dp in extra_parts
                          if len(p) > len(dp) and p[:len(dp)] == dp and (is_dir or len(p) > len(dp) + 1)
                          and is_system_sub(d, p[len(dp)], lower)), None)
            if extra:
                d, dp = extra
                e = s["extras"][d].setdefault(p[len(dp)], {"bytes": 0, "count": 0, "index": {}})
                e["bytes"] += size
                e["count"] += 1
                if not is_dir:
                    e["index"]["/".join(p[len(dp) + 1:])] = size
            elif p[0] == "roms" and len(p) >= 2:
                if len(p) == 2 and not is_dir:
                    s["rootfile_bytes"] += size
                    s["rootfile_count"] += 1
                elif is_dir:
                    r = rom(p[1])
                    r["dirs"] += 1
                    if len(p) > 2:
                        r["dirset"].add("/".join(p[2:]))
                else:
                    r = rom(p[1])
                    r["bytes"] += size
                    r["files"] += 1
                    r["index"]["/".join(p[2:])] = size
                    if not (len(p) == 3 and name in ("_info.txt", "gamelist.xml")):
                        r["games"] += 1
            else:
                s["other_bytes"] += size
                s["other_count"] += 1
                if p[0] in USER_FOLDERS:
                    s["user_bytes"] += size
                if p[0] == "saves" and len(p) >= 3 and not is_dir:
                    s["saves"].setdefault(p[1].lower(), []).append("/".join(p[2:]))
                    s["save_bytes"][p[1].lower()] = s["save_bytes"].get(p[1].lower(), 0) + size
            if progress and seen[0] % 2000 == 0:
                progress(seen[0])
    s["seen"] = seen[0]
    return s


def systems_summary(scan):
    res = []
    for name, r in sorted(scan["roms"].items(), key=lambda kv: kv[0].lower()):
        extra = sum(e["bytes"] for d in per_system(scan) for n, e in scan["extras"][d].items()
                    if n.lower() == name.lower())
        titles = system_index(scan, name).title_count() if r["games"] else 0
        res.append({"name": name, "bytes": r["bytes"], "size": hs(r["bytes"]), "games": titles,
                    "extra_bytes": extra, "arcade": name.lower() in ARCADE})
    return res


def extras_for(scan, selected):
    wanted = set(n.lower() for n in selected)
    return [(d, name, e) for d, systems in scan["extras"].items()
            for name, e in sorted(systems.items()) if name.lower() in wanted]


def rsync_glob_escape(name):
    return re.sub(r"([\[\]*?\\])", r"\\\1", name)


def rsync_filters(selected, scan):
    f = ["--exclude=/lost+found"]  # rsync uses the first rule that matches
    for d, name, _ in extras_for(scan, selected):
        f.append("--include=/{}/{}/***".format(d, rsync_glob_escape(name)))
    wanted = set(n.lower() for n in selected)
    for d in per_system(scan):  # each system's bezels go with it: leave out those of systems not included
        for name in sorted(scan["extras"].get(d, {})):
            if name.lower() not in wanted:
                f.append("--exclude=/{}/{}/".format(d, rsync_glob_escape(name)))
    f += ["--include=/roms/{}/***".format(rsync_glob_escape(n)) for n in selected]
    f += ["--include=/roms/*", "--include=/roms/**/", "--exclude=/roms/**"]
    return f


# ======================================================================
# Gamelists: favourites and games with saves
# ======================================================================
def is_true(text):
    return (text or "").strip().lower() in ("true", "1", "yes")


def norm_game_path(text, system):
    t = (text or "").strip().replace("\\", "/")
    if not t:
        return None
    prefix = "/userdata/roms/{}/".format(system)
    if t.startswith(prefix):
        t = t[len(prefix):]
    elif t.startswith("/"):
        return None
    t = posixpath.normpath(t[2:] if t.startswith("./") else t)
    if t.startswith("..") or t == ".":
        return None
    return t


def share_path(text, system):
    """A game-list path as a path from SHARE's root, wherever it points: './x' and '../x' are relative to
    the system's ROM folder, '/userdata/...' is SHARE itself. None for anything outside SHARE."""
    t = (text or "").strip().replace("\\", "/")
    if t.startswith("/userdata/"):
        t = t[len("/userdata/"):]
    elif t.startswith("/") or not t:
        return None
    else:
        t = "roms/{}/{}".format(system, t)
    t = posixpath.normpath(t)
    return None if t.startswith("..") or t == "." else t


def resolve_ref(scan, p):
    """A path from SHARE's root as it's really spelt on the drive, if it's a file in a ROM folder or a
    per-system bezel folder (the places the folder rules may leave out). None otherwise: missing,
    or somewhere that's always copied anyway."""
    parts = p.split("/") if p else []
    if len(parts) > 2 and parts[0] == "roms":
        name = parts[1] if parts[1] in scan["roms"] else next(
            (k for k in scan["roms"] if k.lower() == parts[1].lower()), None)
        if not name:
            return None
        idx = system_index(scan, name)
        actual = idx.find("/".join(parts[2:]))
        return "roms/{}/{}".format(name, actual) if actual and actual in idx.index else None
    for d in per_system(scan):
        dp = d.split("/")
        if parts[:len(dp)] == dp and len(parts) > len(dp) + 1:
            e = scan["extras"].get(d, {}).get(parts[len(dp)])
            return p if e and "/".join(parts[len(dp) + 1:]) in e["index"] else None
    return None


def media_refs(scan, system, el):
    """Files one gamelist.xml entry (a game or a folder) points to: artwork, videos, manuals, maps...
    wherever they are on SHARE. The game's own <path> isn't included."""
    refs = set()
    for child in el:
        v = (child.text or "").strip()
        if child.tag != "path" and v and "://" not in v and (v.startswith(("./", "../", "/userdata/")) or
                                                             ("/" in v and posixpath.splitext(v)[1].lower() in MEDIA_EXT)):
            actual = resolve_ref(scan, share_path(v, system))
            if actual:
                refs.add(actual)
    return refs


def gamelist_refs(scan, system):
    """Every file a system's whole gamelist.xml points to (cached)."""
    cache = scan.setdefault("_refs", {})
    if system not in cache:
        refs = set()
        root = load_gamelist(scan["root"], system)[0] if scan.get("root") else None
        if root is not None:
            for el in root:
                refs |= media_refs(scan, system, el)
        cache[system] = refs
    return cache[system]


def pass1_copies(scan, sel, path):
    """Whether the folder rules (rsync pass 1) copy this path, for the lower-case system names in sel."""
    parts = path.split("/")
    if parts[0] == "roms":
        return len(parts) == 2 or parts[1].lower() in sel
    for d in per_system(scan):
        dp = d.split("/")
        if parts[:len(dp)] == dp and len(parts) > len(dp) + 1:
            return parts[len(dp)].lower() in sel
    return True


def extra_files(scan, selected, games):
    """Files copied one by one (pass 2): the picked games' files, plus whatever the included systems'
    game lists point to outside their own folders (artwork kept in another ROM folder, say).
    Only what the folder rules don't copy already, so nothing is counted twice."""
    sel = set(n.lower() for n in selected)
    files = set(f for g in games for f in g["files"])
    for name in selected:
        if name in scan["roms"]:
            files |= gamelist_refs(scan, name)
    return set(f for f in files if not pass1_copies(scan, sel, f))


DISC_MARK = re.compile(r"\s*[\(\[](?:disc|disk|cd|dvd|side|track)\s*[0-9a-z]{1,3}(?:\s*of\s*\d+)?[\)\]]", re.I)


def title_stem(stem):
    """'Final Fantasy VII (USA) (Disc 2)' -> 'Final Fantasy VII (USA)'; same for (Track 01), (CD 1) etc."""
    return re.sub(r"\s+", " ", DISC_MARK.sub("", stem)).strip() or stem  # spacing varies: "(USA)  (Rev 1)"


def is_media(system, rel, ext):
    """Artwork or a video rather than a game file? (A PICO-8 cart is a .png, but still a game.)"""
    ext = ext.lower()
    if ext not in MEDIA_EXT:
        return False
    return ext not in ROM_MEDIA_EXT.get(system.lower(), ()) or rel.split("/", 1)[0].lower() in MEDIA_DIRS


class SystemIndex:
    """Lookup tables for one ROM folder."""

    def __init__(self, scan, system):
        r = scan["roms"][system]
        self.system = system
        self.index, self.dirset = r["index"], r["dirset"]
        self.lower = {k.lower(): k for k in self.index}
        self.lower_dirs = {k.lower(): k for k in self.dirset}
        self.siblings, self.media, self.top, self.roms = {}, {}, {}, {}
        self.by_dir = {}  # (folder, name without its extension) -> game file, e.g. ("mame2003plus", "kinst")
        self.root = scan.get("root")
        self._listed, self._bios = None, {}
        for rel in self.index:
            d, name = posixpath.split(rel)
            for i, ch in enumerate(name):
                if ch == ".":
                    self.siblings.setdefault((d, name[:i]), []).append(rel)
            base, ext = posixpath.splitext(name)
            media = is_media(system, rel, ext)
            if media:
                for i, ch in enumerate(base):
                    if ch == "-":
                        self.media.setdefault(base[:i], []).append(rel)
            if not d:
                self.top.setdefault(base, rel)
            first = rel.split("/", 1)[0].lower()
            if (not media and first not in MEDIA_DIRS
                    and name not in ("gamelist.xml", "_info.txt") and ext.lower() not in (".xml", ".cfg")):
                self.roms.setdefault(name, rel)
                self.roms.setdefault(base, rel)
                self.by_dir.setdefault((d, base), rel)
        for rel in self.dirset:
            name = posixpath.basename(rel)
            base, ext = posixpath.splitext(name)
            if ext and rel.split("/", 1)[0].lower() not in MEDIA_DIRS:
                self.roms.setdefault(name, rel)
                self.roms.setdefault(base, rel)
        # Group files into games: all discs, tracks and playlists of one title count once,
        # artwork and game lists don't count, and a game folder (e.g. Game.ps3) is one game.
        gamedirs = set(d for d in self.dirset if posixpath.splitext(posixpath.basename(d))[1]
                       and d.split("/", 1)[0].lower() not in MEDIA_DIRS)
        self.key_of, self.groups = {}, {}
        for rel in self.index:
            key = self.game_key(rel, gamedirs, system)
            if key:
                self.key_of[rel] = key
                self.groups.setdefault(key, []).append(rel)
        # A folder named after a game holds more of it: MAME keeps a game's disc images in
        # <set>/<disc>.chd beside <set>.zip, so kinst/kinst.chd is part of kinst.zip.
        for rel in list(self.key_of):
            dd = posixpath.dirname(rel)
            if not dd:
                continue
            owner = self.by_dir.get(posixpath.split(dd))
            if owner and owner != rel and owner in self.key_of and not self.key_of[owner].startswith("dir:"):
                old, new = self.key_of[rel], self.key_of[owner]
                if old != new:
                    g = self.groups.get(old, [])
                    if rel in g:
                        g.remove(rel)
                    if not g:
                        self.groups.pop(old, None)
                    self.key_of[rel] = new
                    self.groups.setdefault(new, []).append(rel)
        # A playlist's discs are one game, whatever they're called: "Slam City (Disc 1) (Fingers)" and
        # "(Disc 2) (Juice)", or "Game (USA)  (Rev 1).m3u" listing "Game (USA) (Disc 1) (Rev 1).chd".
        root = scan.get("root")
        for rel in sorted(r_ for r_ in self.index if r_.lower().endswith(".m3u") and r_ in self.key_of):
            target = self.key_of[rel]
            for linked in linked_files(root, system, rel) if root else []:
                actual = self.find(linked)
                old = self.key_of.get(actual) if actual else None
                if old and old != target and not old.startswith("dir:"):
                    for x in self.groups.pop(old, []):
                        self.key_of[x] = target
                        self.groups.setdefault(target, []).append(x)
        self.dir_paths = {}
        for d in gamedirs:
            self.key_of[d] = "dir:" + d.lower()
            self.dir_paths["dir:" + d.lower()] = d

    @staticmethod
    def game_key(rel, gamedirs, system=""):
        parts = rel.split("/")
        for i in range(1, len(parts)):
            anc = "/".join(parts[:i])
            if anc in gamedirs:
                return "dir:" + anc.lower()
        d, name = posixpath.split(rel)
        base, ext = posixpath.splitext(name)
        if (parts[0].lower() in MEDIA_DIRS or is_media(system, rel, ext) or ext.lower() in (".xml", ".cfg")
                or name in ("gamelist.xml", "_info.txt") or name.startswith(".")):
            return None
        return d.lower() + "/" + title_stem(base).lower()

    def title_count(self):
        return len(set(self.key_of.values()))

    def listed(self):
        """Files that have an entry in the system's gamelist.xml (empty if there's no gamelist)."""
        if self._listed is None:
            self._listed = set()
            root_el = load_gamelist(self.root, self.system)[0] if self.root else None
            if root_el is not None:
                for el in root_el:
                    if el.tag == "game":
                        r_ = norm_game_path(el.findtext("path"), self.system)
                        if r_:
                            self._listed.add(self.find(r_) or r_)
        return self._listed

    def bios_files(self, folder):
        """Arcade BIOS and device files in one folder: the known names, plus archives with no
        gamelist entry (which is how scrapers leave BIOS files: neogeo.zip, stvbios.zip...),
        as long as there are only a few of them rather than a pile of unscraped games."""
        if folder not in self._bios:
            res = set()
            for b in ARCADE_BIOS:
                for ext in (".zip", ".7z"):
                    rel = posixpath.join(folder, b + ext) if folder else b + ext
                    if rel in self.index:
                        res.add(rel)
            listed = self.listed()
            if listed:
                loose = [rel for (dd, _), rel in self.by_dir.items()
                         if dd == folder and rel.lower().endswith((".zip", ".7z")) and rel not in listed]
                if len(loose) <= 40:
                    res.update(loose)
            self._bios[folder] = sorted(res)
        return self._bios[folder]

    def find(self, rel):
        if rel in self.index or rel in self.dirset:
            return rel
        return self.lower.get(rel.lower()) or self.lower_dirs.get(rel.lower())

    def under(self, d):
        pre = d + "/"
        return [k for k in self.index if k.startswith(pre)]


def title_id(system, key):
    """One id per game (title), shared by the per-system picker and the extras step."""
    return system + "|" + key


REP_ORDER = (".m3u", ".cue", ".gdi", ".ccd", ".toc", ".mds", ".cdi", ".chd", ".iso")


def system_titles(scan, share_dir, system):
    """Every game in one system, one entry per title, with the files it needs. Cached."""
    cache = scan.setdefault("_titles", {})
    if system in cache:
        return cache[system]
    idx = system_index(scan, system)
    root, _ = load_gamelist(share_dir, system)
    entries = {}
    if root is not None:
        for el in root:
            if el.tag == "game":
                rel = norm_game_path(el.findtext("path"), system)
                actual = idx.find(rel) if rel else None
                if actual:
                    entries[actual] = el
    members = {}
    for rel, key in idx.key_of.items():
        members.setdefault(key, []).append(rel)
    titles = {}
    for key, rels in members.items():
        if key.startswith("dir:"):
            d = idx.dir_paths.get(key)
            if not d:
                continue
            paths = [d]
        else:
            listed = sorted(x for x in rels if x in entries)
            if listed:
                paths = listed
            else:
                def rank(x):
                    ext = posixpath.splitext(x)[1].lower()
                    return (REP_ORDER.index(ext) if ext in REP_ORDER else len(REP_ORDER), x.lower())
                paths = [sorted(rels, key=rank)[0]]
        el = entries.get(paths[0])
        name = (el.findtext("name") if el is not None else "") or posixpath.splitext(posixpath.basename(paths[0]))[0]
        files = set()
        for path in paths:
            files |= collect_game_files(scan, share_dir, system, path, entries.get(path))
        gid = title_id(system, key)
        size = sum(file_size(scan, f) for f in files)
        titles[gid] = {"key": gid, "system": system, "path": paths[0], "paths": paths, "name": title_stem(name.strip()),
                       "fav": any(is_true(entries[x].findtext("favorite")) for x in paths if x in entries),
                       "saves": 0, "srm": 0, "cols": [], "files": sorted(files), "bytes": size, "size": hs(size)}
    cache[system] = titles
    return titles


def system_index(scan, system):
    if system not in scan["_idx"]:
        scan["_idx"][system] = SystemIndex(scan, system)
    return scan["_idx"][system]


def load_gamelist(share_dir, system):
    path = os.path.join(share_dir, "roms", system, "gamelist.xml")
    if not os.path.isfile(path):
        return None, None
    try:
        return ET.parse(path).getroot(), None
    except (ET.ParseError, OSError) as e:
        return None, "Couldn't read the {} game list ({})".format(system, e)


def read_text(path, limit=1024 * 1024):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def linked_files(share_dir, system, rel):
    """Files that a .cue, .gdi or .m3u refers to."""
    text = read_text(os.path.join(share_dir, "roms", system, rel))
    ext = posixpath.splitext(rel)[1].lower()
    names = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ext == ".cue":
            m = re.match(r'(?i)^FILE\s+"?(.*?)"?\s+\w+$', line)
            if m:
                names.append(m.group(1))
        elif ext == ".gdi":
            m = re.match(r'^\d+\s+\d+\s+\d+\s+\d+\s+("([^"]+)"|(\S+))', line)
            if m:
                names.append(m.group(2) or m.group(3))
        elif ext == ".m3u":
            names.append(line)
    base = posixpath.dirname(rel)
    return [posixpath.normpath(posixpath.join(base, n.replace("\\", "/"))) for n in names]


def collect_game_files(scan, share_dir, system, rel, el):
    """Every file a game needs: the ROM, linked files, artwork and bezels (paths from SHARE's root)."""
    idx = system_index(scan, system)
    found = set()

    def add(r):
        actual = idx.find(r)
        if not actual:
            return
        if actual in idx.dirset:
            found.update(idx.under(actual))
        else:
            found.add(actual)

    add(rel)
    key = idx.key_of.get(idx.find(rel) or rel)
    if key and not key.startswith("dir:"):
        found.update(idx.groups.get(key, []))  # other discs / tracks / playlist of the same game
    d, name = posixpath.split(rel)
    stem = posixpath.splitext(name)[0] if "." in name else name
    for x in idx.siblings.get((d, stem), []):
        found.add(x)
    if posixpath.join(d, stem) in idx.dirset:
        add(posixpath.join(d, stem))
    queue = [x for x in list(found) if posixpath.splitext(x)[1].lower() in (".cue", ".gdi", ".m3u")]
    done = set()
    while queue:
        q = queue.pop()
        if q in done:
            continue
        done.add(q)
        for linked in linked_files(share_dir, system, q):
            actual = idx.find(linked)
            if actual and actual not in found:
                add(actual)
                if posixpath.splitext(actual)[1].lower() in (".cue", ".gdi", ".m3u"):
                    queue.append(actual)
    elsewhere = set()  # files the game list keeps outside this system's folder (paths from SHARE's root)
    if el is not None:
        # Artwork, videos, manuals and so on are found from the game's gamelist.xml entry, whatever
        # folder each one points to (downloaded_images is only the usual place).
        own = "roms/{}/".format(system)
        for p in media_refs(scan, system, el):
            if p.startswith(own):
                found.add(p[len(own):])
            else:
                elsewhere.add(p)
    for x in idx.media.get(stem, []):
        found.add(x)
    if system.lower() in ARCADE:
        # BIOS files and parent sets sit beside the game (e.g. all in mame/mame2003plus/);
        # if the game's folder has no BIOS files, those at the top of the system are used
        found.update(idx.bios_files(d) or (idx.bios_files("") if d else []))
        for k in range(3, len(stem)):
            parent = idx.by_dir.get((d, stem[:k]))
            if parent and posixpath.splitext(parent)[1] == posixpath.splitext(name)[1]:
                found.add(parent)
    paths = set("roms/{}/{}".format(system, x) for x in found) | elsewhere
    for dname, sysname, e in extras_for(scan, [system]):
        for x in e["index"]:
            if posixpath.basename(x).startswith(stem + "."):
                paths.add("{}/{}/{}".format(dname, sysname, x))
    return paths


def file_size(scan, path):
    parts = path.split("/")
    if parts[0] == "roms":
        return scan["roms"].get(parts[1], {}).get("index", {}).get("/".join(parts[2:]), 0)
    for d in per_system(scan):
        dp = d.split("/")
        if parts[:len(dp)] == dp:
            return scan["extras"][d].get(parts[len(dp)], {}).get("index", {}).get("/".join(parts[len(dp) + 1:]), 0)
    return 0


COLLECTIONS_DIR = "system/configs/emulationstation/collections"


def collection_path(line):
    """The SHARE-relative path a collection line points at (./roms/<system>/<game> or
    /userdata/roms/...), or None for blank lines and comments."""
    t = line.strip().replace("\\", "/")
    if not t or t.startswith("#"):
        return None
    if t.startswith("/userdata/"):
        t = t[len("/userdata/"):]
    elif t.startswith("./"):
        t = t[2:]
    return posixpath.normpath(t)


def read_collections(share_dir):
    """Collections: {file name without .cfg: [share-relative paths]} from every .cfg file in the folder.
    Each line looks like ./roms/<system>/<game>; the system comes from that path."""
    res = {}
    folder = os.path.join(share_dir, COLLECTIONS_DIR)
    for path in sorted(glob.glob(os.path.join(folder, "*.cfg")), key=str.lower):
        name = os.path.basename(path)[:-len(".cfg")]
        res[name] = [t for t in (collection_path(x) for x in read_text(path).splitlines()) if t]
    return res


def trim_collections(share_dir, in_image, untouched=()):
    """Collections can only show games the image has. in_image(path) says whether a game file
    goes in. Lines for games that don't are dropped, and a collection left with no games is left
    out, so Batocera doesn't list collections that open empty. Files in untouched are kept as
    they are. Returns {"write": {rel: trimmed text}, "drop": [rel], "summary": [...]}."""
    res = {"write": {}, "drop": [], "summary": []}
    folder = os.path.join(share_dir, COLLECTIONS_DIR)
    for path in sorted(glob.glob(os.path.join(folder, "*.cfg")), key=str.lower):
        name = os.path.basename(path)
        rel = COLLECTIONS_DIR + "/" + name
        if rel in untouched:
            continue
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                raw = f.read()
        except OSError:
            continue
        lines = raw.splitlines(True)
        keep, games, kept = [], 0, 0
        for line in lines:
            t = collection_path(line)
            if t is None or not t.startswith("roms/"):
                keep.append(line)  # blank lines, comments and anything unusual stay
                continue
            games += 1
            if in_image(t):
                keep.append(line)
                kept += 1
        if not games:
            continue
        res["summary"].append({"name": name[:-len(".cfg")], "rel": rel, "games": games, "kept": kept})
        if not kept:
            res["drop"].append(rel)
        elif kept < games:
            res["write"][rel] = "".join(keep)
    return res


def collections_plan(share_dir, selected, files, view=None):
    """What happens to each collection for these choices (see trim_collections). A game is in the
    image if its whole system is, or its files are picked; the Files step's changes count too.
    A collection file the user ticked themselves in the Files step is copied as it is."""
    sel = set(n.lower() for n in selected)
    if view is not None:
        in_image = lambda t: view.effective(t, False)
        untouched = set(k for k, v in view.overrides.items() if v and k.startswith(COLLECTIONS_DIR + "/"))
    else:
        in_image = lambda t: (len(t.split("/")) > 2 and t.split("/")[1].lower() in sel) or t in files
        untouched = set()
    return trim_collections(share_dir, in_image, untouched)


def classify_saves(files):
    """Split a system's save files into save states that have a screenshot
    (what Batocera's save menu shows) and other save files such as .srm."""
    names = set(files)
    states, others = [], []
    for f in files:
        if f.lower().endswith(".png"):
            continue
        (states if f + ".png" in names else others).append(posixpath.basename(f))
    return states, others


def match_save(name, romnames):
    for i, ch in enumerate(name):
        if ch == ".":
            rel = romnames.get(name[:i])
            if rel:
                return rel
    return None


def find_candidates(scan, share_dir, selected):
    """Favourites, collection games and games with saves in every system. Games from systems
    that are fully included are marked "whole": they're shown as already included."""
    sel = set(n.lower() for n in selected)
    games, warnings, makers = {}, [], {}
    for system, r in sorted(scan["roms"].items(), key=lambda kv: kv[0].lower()):
        if not r["games"]:
            continue
        idx = system_index(scan, system)
        root, err = load_gamelist(share_dir, system)
        if err:
            warnings.append(err)
        entries = {}
        if root is not None:
            for el in root:
                if el.tag == "game":
                    rel = norm_game_path(el.findtext("path"), system)
                    actual = idx.find(rel) if rel else None
                    if actual:
                        entries[actual] = el

        def game(rel, system=system, entries=entries):
            key = system + "/" + rel
            if key not in games:
                el = entries.get(rel)
                name = (el.findtext("name") if el is not None else "") or posixpath.splitext(posixpath.basename(rel))[0]
                games[key] = {"key": key, "system": system, "path": rel, "name": name.strip(),
                              "fav": False, "saves": 0, "srm": 0, "cols": [], "_el": el,
                              "whole": system.lower() in sel}
            return games[key]
        makers[system.lower()] = (game, idx)

        for rel, el in entries.items():
            if is_true(el.findtext("favorite")):
                game(rel)["fav"] = True
        states, others = classify_saves(scan["saves"].get(system.lower(), []))
        for name in states:
            rel = match_save(name, idx.roms)
            if rel:
                game(rel)["saves"] += 1
        for name in others:
            rel = match_save(name, idx.roms)
            if rel:
                game(rel)["srm"] += 1
    collections = []
    for cname, items in read_collections(share_dir).items():
        info_ = {"name": cname, "total": len(items), "included": 0, "added": 0, "missing": 0,
                 "systems": sorted(set(i.split("/")[1] for i in items if i.startswith("roms/") and i.count("/") >= 2),
                                   key=str.lower)}
        for item in items:
            parts = item.split("/")  # roms/<system>/<game path>
            if len(parts) < 3 or parts[0] != "roms":
                info_["missing"] += 1
                continue
            system = next((n for n in scan["roms"] if n.lower() == parts[1].lower()), None)
            maker = makers.get(system.lower()) if system else None
            actual = maker[1].find("/".join(parts[2:])) if maker else None
            if not actual:
                info_["missing"] += 1
                continue
            g = maker[0](actual)
            if cname not in g["cols"]:
                g["cols"].append(cname)
            info_["included" if g["whole"] else "added"] += 1
        collections.append(info_)
    merged = {}
    for g in sorted(games.values(), key=lambda g: g["path"].lower()):
        idx = system_index(scan, g["system"])
        mk = title_id(g["system"], idx.key_of.get(g["path"], g["path"].lower()))
        m = merged.get(mk)
        if not m:
            m = merged[mk] = dict(g, paths=[], els=[], named=False, key=mk)
            m["name"] = title_stem(g["name"])
        m["paths"].append(g["path"])
        m["els"].append(g["_el"])
        if g["_el"] is not None and not m["named"]:
            m["name"], m["named"] = title_stem(g["name"]), True
        m["fav"] = m["fav"] or g["fav"]
        if m is not g:
            m["saves"] += g["saves"] if m["paths"][0] != g["path"] else 0
            m["srm"] += g["srm"] if m["paths"][0] != g["path"] else 0
        for c in g["cols"]:
            if c not in m["cols"]:
                m["cols"].append(c)
    for m in merged.values():
        files = set()
        for path, el in zip(m["paths"], m["els"]):
            files |= collect_game_files(scan, share_dir, m["system"], path, el)
        for k in ("_el", "els", "named"):
            m.pop(k, None)
        m["files"] = sorted(files)
        m["bytes"] = sum(file_size(scan, f) for f in files)
        m["size"] = hs(m["bytes"])
    ordered = sorted(merged.values(), key=lambda g: (g["system"].lower(), g["name"].lower()))
    return {"games": ordered, "warnings": warnings, "collections": collections}


def indent_xml(elem, level=0):
    pad = "\n" + "\t" * level
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = pad + "\t"
        for child in elem:
            indent_xml(child, level + 1)
        if not child.tail or not child.tail.strip():
            child.tail = pad
    if level and (not elem.tail or not elem.tail.strip()):
        elem.tail = pad


def build_gamelists(scan, share_dir, games):
    """Trimmed gamelist.xml files for systems that are only partly included."""
    by_system = {}
    for g in games:
        by_system.setdefault(g["system"], set()).update(g.get("paths") or [g["path"]])
    result = {}
    for system, rels in by_system.items():
        root, _ = load_gamelist(share_dir, system)
        if root is None:
            continue
        idx = system_index(scan, system)
        parents = set()
        for rel in rels:
            d = posixpath.dirname(rel)
            while d:
                parents.add(d)
                d = posixpath.dirname(d)
        new = ET.Element(root.tag, root.attrib)
        for el in root:
            rel = norm_game_path(el.findtext("path"), system) if el.tag in ("game", "folder") else None
            actual = idx.find(rel) if rel else None
            if el.tag == "game" and actual not in rels:
                continue
            if el.tag == "folder" and actual not in parents:
                continue
            item = copy.deepcopy(el)
            item.tail = None
            new.append(item)
        indent_xml(new)
        text = '<?xml version="1.0"?>\n' + ET.tostring(new, encoding="unicode") + "\n"
        result["roms/{}/gamelist.xml".format(system)] = text
    return result


# ======================================================================
# Sizes and the build plan
# ======================================================================
def selection_totals(scan, selected, games):
    roms = scan["roms"]
    extras = extras_for(scan, selected)
    size = (scan["other_bytes"] + scan["rootfile_bytes"] + sum(roms[n]["bytes"] for n in selected)
            + sum(e["bytes"] for _, _, e in extras))
    count = (scan["other_count"] + scan["rootfile_count"] + sum(r["dirs"] for r in roms.values())
             + sum(roms[n]["files"] for n in selected) + sum(e["count"] for _, _, e in extras))
    files = sorted(extra_files(scan, selected, games))
    extra_bytes = sum(file_size(scan, f) for f in files)
    return size, count, files, extra_bytes


def issue(level, stage, text, detail=""):
    """One problem for the summary: level "error" (something is missing or wrong in the image)
    or "warn" (worth knowing, may not matter)."""
    return {"level": level, "stage": stage, "text": text, "detail": detail}


def known_problems(scan, share_dir, selected, games):
    """Problems found before anything is copied: places the scan couldn't read, and game lists
    that can't be read for systems going into the image."""
    out = []
    for rel, why in scan.get("unreadable", [])[:200]:
        out.append(issue("warn", "Scanning your drive", "Couldn't read {} ({}). Anything in it may be missing from "
                                                           "the image.".format(rel, why)))
    if len(scan.get("unreadable", [])) > 200:
        out.append(issue("warn", "Scanning your drive", "...and {} more places that couldn't be read.".format(
            len(scan["unreadable"]) - 200)))
    picked = sorted(set(g["system"] for g in games if g["system"] not in selected))
    for name in list(selected) + picked:
        if name not in scan["roms"]:
            continue
        err = load_gamelist(share_dir, name)[1]
        if err and name in selected:
            out.append(issue("warn", "Reading game lists", err + ". The {} folder is copied in full, but artwork "
                             "it points to outside that folder can't be found.".format(name)))
        elif err:
            out.append(issue("error", "Reading game lists", err + ". No game list was written for {} in the image, so "
                             "Batocera will list its games by file name, without artwork or descriptions.".format(name)))
    return out


def verify_issues(v):
    """Problems from the copy check, if one was run."""
    out = []
    if not v:
        return out
    for rel in v.get("bad") or []:
        out.append(issue("error", "Checking the copy", "{} doesn't match your drive".format(rel)))
    if v.get("bad_count", 0) > len(v.get("bad") or []):
        out.append(issue("error", "Checking the copy", "...and {:,} more files that don't match".format(
            v["bad_count"] - len(v["bad"]))))
    if v.get("skipped"):
        out.append(issue("warn", "Checking the copy", "{:,} file(s) couldn't be compared because they couldn't be "
                         "read".format(v["skipped"])))
    return out


def report_context(label, scan, selected, games, plan, view=None):
    """What was chosen for the image, for the summary on the Done page and the saved report."""
    secs = []
    sel = sorted(selected, key=str.lower)
    rows = []
    for n in sel:
        r = scan["roms"].get(n, {})
        t = system_index(scan, n).title_count() if r.get("games") else 0
        rows.append("{}: {:,} game{}, {}".format(n, t, "" if t == 1 else "s", hs(r.get("bytes", 0))))
    secs.append({"title": "Systems included in full", "items": rows})
    left = sorted((n for n, r in scan["roms"].items() if n not in selected and r.get("games")
                   and system_index(scan, n).title_count()), key=str.lower)
    if left:
        secs.append({"title": "Systems left out (their folders are kept, empty)", "items": [", ".join(left)]})
    singles = sorted((g for g in games if g["system"] not in selected), key=lambda g: (g["system"].lower(), g["name"].lower()))
    if singles:
        secs.append({"title": "Single games from other systems", "items": [
            "{}: {} ({})".format(g["system"], g["name"], g.get("size") or hs(g.get("bytes", 0))) for g in singles]})
    gl = ["Trimmed game list for {} (just the games picked from it)".format(k.split("/")[1]) for k in sorted(plan["gamelists"])]
    gl += ["Collection '{}' trimmed to the games in the image".format(posixpath.basename(k)[:-4])
           for k in sorted(plan.get("collections") or {})]
    gl += ["Collection '{}' left out: none of its games are in the image".format(posixpath.basename(k)[:-4])
           for k in sorted(plan.get("collections_dropped_names") or [])]
    if gl:
        secs.append({"title": "Game lists and collections", "items": gl})
    picked_files = set(f for g in games for f in g["files"])
    refs = sorted(f for f in plan["files_from"] if f not in picked_files and (not view or f not in view.overrides))
    if refs:
        secs.append({"title": "Artwork that included systems' game lists keep outside their folders", "items": refs})
    ch = []
    if view:
        for k, v in sorted(view.overrides.items()):
            ch.append(("Ticked: " if v else "Left out: ") + k)
        for a in view.adds:
            ch.append("Added from your computer: {} into SHARE/{}".format(a["src"], a["dest"] or ""))
    if ch:
        secs.append({"title": "Your changes on the Files step", "items": ch})
    bez = ["{}/{}".format(d, n) for d, n, _ in extras_for(scan, selected)]
    if bez:
        secs.append({"title": "Bezels (per-system folders for the included systems)", "items": bez})
    return {"label": label, "batocera": scan.get("batocera"), "sections": secs, "spare": plan.get("spare"),
            "size": plan["size"]}


def written_note(v):
    """Why the copy check counts fewer files than were copied: trimmed game lists and collections
    are made for the image, so there's nothing on the drive to compare them with."""
    n = (v or {}).get("written") or 0
    return " ({} trimmed game list{} or collection{} made for the image {} compared)".format(
        n, "" if n == 1 else "s", "" if n == 1 else "s", "isn't" if n == 1 else "aren't") if n else ""


def build_report(ctx, result):
    """The Done page's summary: did everything go as expected, what went wrong, and what went in.
    Also as plain text, for saving."""
    issues = list(result.get("issues") or []) + verify_issues(result.get("verify"))
    errors = sum(1 for x in issues if x["level"] == "error")
    warns = len(issues) - errors
    if errors:
        status = "bad"
        headline = "Your image was built, but {} problem{} need{} your attention.".format(
            errors, "" if errors == 1 else "s", "s" if errors == 1 else "")
    elif warns:
        status = "warn"
        headline = "Your image was built. {} thing{} worth checking.".format(warns, "" if warns == 1 else "s")
    else:
        status, headline = "ok", "Everything went as expected."
    st = result.get("stats") or {}
    secs_ = int(st.get("seconds") or 0)
    took = "{} min {} s".format(secs_ // 60, secs_ % 60) if secs_ >= 60 else "{} s".format(secs_)
    image = ["Saved as " + result["path"],
             "Size {} (with {} GB of free space for saves and more)".format(hs(ctx["size"]), ctx.get("spare")),
             "Made from {}{}".format(ctx["label"], " (Batocera {})".format(ctx["batocera"]) if ctx.get("batocera") else ""),
             "Built {} in {}".format(time.strftime("%Y-%m-%d %H:%M"), took)]
    if result.get("local"):
        image.append("Built on this computer, then copied to the drive (the copy on this computer was removed)")
    if st.get("files"):
        image.append("{:,} files ({}) copied".format(st["files"], hs(st.get("bytes", 0))))
    checks = []
    if "fsck" in st:
        checks.append("Filesystem check: " + ("passed" if st["fsck"] else "found problems"))
    v = result.get("verify")
    if v:
        checks.append("Copy check: " + ("{:,} file(s) didn't match your drive".format(v["bad_count"]) if v["bad_count"]
                                        else "all {:,} files ({}) match your drive{}".format(v["checked"], hs(v["bytes"]), written_note(v))))
    else:
        checks.append("Copy check: not run ('Check the copy afterwards' was left unticked)")
    sections = [{"title": "The image", "items": image}] + ctx["sections"] + [{"title": "Checks", "items": checks}]
    lines = [APP + " " + VERSION + ": build report", "=" * 60, headline, ""]
    if issues:
        lines.append("PROBLEMS ({} error{}, {} warning{})".format(errors, "" if errors == 1 else "s", warns, "" if warns == 1 else "s"))
        lines.append("-" * 60)
        for x in issues:
            lines.append("[{}] {}: {}".format("ERROR" if x["level"] == "error" else "WARNING", x["stage"], x["text"]))
            for d in (x.get("detail") or "").splitlines():
                lines.append("        " + d)
        lines.append("")
    for sec in sections:
        lines.append("{} ({})".format(sec["title"].upper(), len(sec["items"])) if len(sec["items"]) > 1 else sec["title"].upper())
        lines.append("-" * 60)
        lines += ["  " + i for i in sec["items"]]
        lines.append("")
    return {"status": status, "headline": headline, "errors": errors, "warns": warns, "issues": issues,
            "sections": sections, "text": "\n".join(lines) + "\n"}


def update_room(src, scan):
    """Space Batocera's built-in updater needs: it downloads the new version (boot.tar.xz) into
    SHARE's system/upgrade folder before installing it. Sized from the system files on the drive's
    BATOCERA partition when it's readable (the download is about the same size), else 3 GB.
    None if updates are turned off in batocera.conf."""
    conf = read_batocera_conf(scan["root"]) if scan.get("root") else {}
    if conf.get("updates.enabled", "1").strip() == "0":
        return None
    boot_dir = getattr(src, "boot_dir", None)
    if boot_dir:
        total = 0
        for name in ("batocera", "linux", "initrd.gz", "rufomaculata"):
            try:
                total += os.path.getsize(os.path.join(boot_dir, "boot", name))
            except OSError:
                pass
        if total > 500 * MIB:
            return total * 110 // 100
    return 3 * GIB


def recommend_space(scan, systems, src=None):
    """Free space to build in, from what this image needs rather than how big its games are:
    working room, room for the included systems' saves to grow, room for a Batocera update if
    updates are on, and extra for systems known for big saves and shader caches.
    Returns (GB, heavy systems, medium systems, [(what, bytes)])."""
    heavy = [n for n in systems if n.lower() in HEAVY]
    medium = [n for n in systems if n.lower() in MEDIUM]
    sel = set(n.lower() for n in systems)
    saves = sum(b for k, b in scan.get("save_bytes", {}).items() if k in sel)
    shots = max(scan["user_bytes"] - sum(scan.get("save_bytes", {}).values()), 0)
    parts = [("Working room: logs, caches, temporary files, theme and artwork downloads", GIB),
             ("Room for the included systems' saves ({}) to double".format(hs(saves)) if saves else
              "Saves for the included systems (none yet: the working room covers the first ones)", saves)]
    if shots:
        parts.append(("Room for screenshots and recordings ({} now) to grow by a quarter".format(hs(shots)), shots // 4))
    upd = update_room(src, scan)
    if upd:
        parts.append(("Room to update Batocera from inside the image (the update downloads here first)", upd))
    if heavy:
        parts.append(("Big saves and shader caches: " + ", ".join(heavy), 10 * GIB))
    if medium:
        parts.append(("Large memory cards or save states: " + ", ".join(medium), 2 * GIB))
    rec = max(2, -(-(sum(b for _, b in parts) - GIB // 10) // GIB))  # whole GB, ignoring a sliver over
    return rec, heavy, medium, parts


def layout(src, data_bytes, count, spare_gb):
    data = (data_bytes + count * 4096) * 110 // 100 + spare_gb * GIB + 512 * MIB
    size = ((src.boot_bytes() + data) // MIB + 2) * MIB
    inodes = max(count * 2 + 100000, data // 65536)
    return size, inodes


def estimate(src, scan, selected, games, spare, view=None):
    games = [g for g in games if g["system"] not in selected]
    size_sel, count, files, extra_bytes = selection_totals(scan, selected, games)
    data_bytes = size_sel + extra_bytes
    nfiles = count + len(files)
    changes = view.changes() if view else None
    if changes:  # ticks, unticks and additions from the Files step
        data_bytes += changes["delta_bytes"] + changes["add_bytes"]
        nfiles += changes["delta_count"] + changes["add_count"]
        files = changes["files_from"]
    size, inodes = layout(src, max(data_bytes, 0), max(nfiles, 0), spare)
    systems = list(selected) + sorted(set(g["system"] for g in games))
    rec, heavy, medium, parts = recommend_space(scan, systems, src)
    return {"boot_bytes": src.boot_bytes(), "data_bytes": data_bytes, "games_bytes": extra_bytes,
            "size": size, "inodes": inodes, "files": files, "count": count, "pass1": size_sel,
            "rec": rec, "heavy": heavy, "medium": medium, "user_bytes": scan["user_bytes"],
            "rec_parts": [[t, hs(b) if b else "none yet"] for t, b in parts],
            "changes": changes, "problems": known_problems(scan, src.share_dir, selected, games)}


def make_plan(src, scan, selected, games, dest, spare, view=None):
    games = [g for g in games if g["system"] not in selected]  # whole systems are copied in full
    est = estimate(src, scan, selected, games, spare, view)
    ch = est["changes"] or {"excludes": [], "adds": [], "add_bytes": 0}
    gamelists = build_gamelists(scan, src.share_dir, games)
    if view:  # a trimmed game list the user unticked in the Files step isn't written
        gamelists = {k: v for k, v in gamelists.items() if view.effective(k, False)}
    files = extra_files(scan, selected, games)
    cols = collections_plan(src.share_dir, selected, files, view)
    if view:  # nor is a collection the user unticked
        cols["write"] = {k: v for k, v in cols["write"].items() if view.effective(k, False)}
    user = real_user()
    return {
        "version": 1, "source": src.worker_spec(), "share_start": src.share_start(),
        "output": dest, "size": est["size"], "inodes": est["inodes"],
        "filters": ["--exclude=/" + rsync_glob_escape(x) for x in ch["excludes"] + cols["drop"]] + rsync_filters(selected, scan),
        "files_from": est["files"], "gamelists": gamelists, "collections": cols["write"],
        "collections_dropped": len(cols["drop"]), "collections_dropped_names": cols["drop"],
        "issues": est["problems"], "spare": spare,
        "adds": ch["adds"], "add_bytes": ch["add_bytes"],
        "pass1_bytes": est["pass1"], "pass2_bytes": est["games_bytes"],
        "owner": [user.pw_uid, user.pw_gid],
    }


# ======================================================================
# The Files step: what will be in the image, with the user's own changes
# ======================================================================
def clean_rel(path):
    """A safe path relative to SHARE's root, or None."""
    t = posixpath.normpath((path or "").replace("\\", "/").strip("/"))
    if t in ("", ".") or t.startswith("..") or "/../" in "/" + t + "/":
        return None
    return t


def count_files(path):
    """Regular files at or under path, links not followed: what rsync counts as files copied."""
    try:
        if os.path.islink(path) or not os.path.isdir(path):
            return 1 if os.path.isfile(path) and not os.path.islink(path) else 0
    except OSError:
        return 0
    n = 0
    for dirpath, _, filenames in os.walk(path):
        for f in filenames:
            try:
                if _stat_isreg(os.lstat(os.path.join(dirpath, f)).st_mode):
                    n += 1
            except OSError:
                pass
    return n


def _stat_isreg(mode):
    return (mode & 0o170000) == 0o100000


class RateMeter:
    """Speed over the last few seconds, so it follows what the copy is doing now."""

    def __init__(self, window=4.0):
        self.window = window
        self.samples = collections.deque()

    def reset(self):
        self.samples.clear()

    def add(self, done):
        now = time.monotonic()
        s = self.samples
        if s and done < s[-1][1]:
            s.clear()
        s.append((now, done))
        while len(s) > 2 and now - s[0][0] > self.window:
            s.popleft()
        span = now - s[0][0]
        return int((done - s[0][1]) / span) if span >= 0.75 else None


XFR = re.compile(rb"xfr#(\d+)")
_RSYNC_LIVE = []


def rsync_live_args():
    """Options so rsync reports as it goes: unbuffered output where supported (piped output
    can otherwise arrive in bursts), and a line per file, counted as a second check on xfr#."""
    if not _RSYNC_LIVE:
        opts = ["--out-format=%i %n"]
        if "--outbuf" in run(["rsync", "--help"], check=False).stdout:
            opts.insert(0, "--outbuf=N")
        _RSYNC_LIVE.append(opts)
    return list(_RSYNC_LIVE[0])


class FileCounter:
    """Files copied so far, from rsync's xfr# and from its per-file lines (whichever is ahead).
    A per-file line appears as a copy starts, so the file in progress isn't counted yet."""

    def __init__(self):
        self.xfr = self.started = 0

    def feed(self, line):
        """Returns True if the line was a per-file line."""
        if line[:2] == b">f":
            self.started += 1
            return True
        if line[:1] in (b"<", b"c", b"h", b".", b"*"):
            return True
        x = XFR.search(line)
        if x:
            self.xfr = max(self.xfr, int(x.group(1)))
        return False

    @property
    def done(self):
        return max(self.xfr, self.started - 1)


def tree_size(path):
    """Bytes and number of files under path (or of the file itself), without following links."""
    total = count = 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0
    if not os.path.isdir(path) or os.path.islink(path):
        return st.st_size, 1
    for dirpath, dirnames, filenames in os.walk(path):
        for n in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
                count += 1
            except OSError:
                pass
        count += len(dirnames)
    return total, count


class PlanView:
    """Answers "will this path be in the image?" the same way the copy does (rsync rules plus
    the extra-games file list), then applies the user's overrides from the Files step:
    {path: True/False} for things ticked or unticked, and additions copied in from the computer."""

    def __init__(self, scan, share_dir, selected, games, overrides=None, adds=None):
        self.scan, self.share_dir = scan, share_dir
        self.sel = set(n.lower() for n in selected)
        games = [g for g in games if g["system"] not in selected]
        self.files = extra_files(scan, selected, games)
        # of those, the ones only there because an included system's gamelist.xml points to them
        self.refs = self.files - set(f for g in games for f in g["files"])
        # Systems only partly included get a trimmed gamelist.xml written for them
        self.gamelists = set("roms/{}/gamelist.xml".format(g["system"]) for g in games
                             if os.path.isfile(os.path.join(share_dir, "roms", g["system"], "gamelist.xml")))
        self.file_dirs = set()
        for f in self.files:
            d = posixpath.dirname(f)
            while d:
                self.file_dirs.add(d)
                d = posixpath.dirname(d)
        self.overrides = {}
        for k, v in (overrides or {}).items():
            k = clean_rel(k)
            if k and isinstance(v, bool):
                self.overrides[k] = v
        self.adds = []
        for a in adds or []:
            src_path = os.path.abspath(a.get("src") or "")
            dest = clean_rel(a.get("dest") or "") if a.get("dest") else ""
            if a.get("src") and dest is not None and os.path.exists(src_path):
                self.adds.append({"src": src_path, "dest": dest})
        # Folders shown as "partly included" because only some of what's in them is copied
        self.partial_dirs = set()
        if any(n.lower() not in self.sel for n, r in scan["roms"].items() if r["games"]):
            self.partial_dirs.add("roms")
        for d in per_system(scan):
            if any(n.lower() not in self.sel for n in scan["extras"].get(d, {})):
                parts = d.split("/")
                for i in range(1, len(parts) + 1):
                    self.partial_dirs.add("/".join(parts[:i]))
        self._changes = None
        cols = collections_plan(share_dir, selected, self.files)  # before the user's own changes
        self.cols_trimmed, self.cols_dropped = set(cols["write"]), set(cols["drop"])
        if self.cols_trimmed or self.cols_dropped:
            parts = COLLECTIONS_DIR.split("/")
            for i in range(1, len(parts) + 1):
                if self.cols_dropped:
                    self.partial_dirs.add("/".join(parts[:i]))

    def planned(self, rel, is_dir):
        parts = rel.split("/")
        if parts[0] == "lost+found":
            return False
        for d in per_system(self.scan):
            dp = d.split("/")
            if len(parts) > len(dp) and parts[:len(dp)] == dp:
                if len(parts) == len(dp) + 1 and not is_dir:
                    return True                      # a file sitting directly in the folder
                if parts[len(dp)].lower() in self.sel or parts[len(dp)] not in self.scan["extras"].get(d, {}):
                    return True                      # an included system, or not a system's folder
                return rel in (self.file_dirs if is_dir else self.files)
        if parts[0] == "roms" and len(parts) >= 2:
            if len(parts) == 2 or parts[1].lower() in self.sel or is_dir:
                return True                          # folders are always created
            return rel in self.files or rel in self.gamelists
        if rel in self.cols_dropped:
            return False                             # a collection with none of its games in the image
        return True

    def override_for(self, rel):
        p = rel
        while True:
            if p in self.overrides:
                return self.overrides[p]
            if "/" not in p:
                return None
            p = p.rsplit("/", 1)[0]

    def effective(self, rel, is_dir):
        o = self.override_for(rel)
        return self.planned(rel, is_dir) if o is None else o

    def dir_state(self, rel):
        """'in', 'out', 'partial', or 'empty' for a folder that's created but gets none of its
        files (an unselected system's ROM folder keeps Batocera's layout, nothing more)."""
        eff = self.effective(rel, True)
        below = [v for k, v in self.overrides.items() if k.startswith(rel + "/")]
        if not eff:
            return "partial" if (True in below or (self.override_for(rel) is None and rel in self.file_dirs)) else "out"
        if False in below:
            return "partial"
        if self.override_for(rel) is not None:
            return "in"
        parts = rel.split("/")
        if rel == "roms" and not self.sel and not any(d.startswith("roms/") for d in self.file_dirs) \
                and not any(k.startswith("roms/") for k, v in self.overrides.items() if v):
            return "empty"
        if rel in self.partial_dirs:
            return "partial"
        if parts[0] == "roms" and len(parts) >= 2 and parts[1].lower() not in self.sel:
            gets_files = (rel in self.file_dirs or True in below
                          or any(g.startswith(rel + "/") and self.effective(g, False) for g in self.gamelists))
            return "partial" if gets_files else "empty"
        for d in per_system(self.scan):
            dp = d.split("/")
            if (len(parts) > len(dp) and parts[:len(dp)] == dp and parts[len(dp)].lower() not in self.sel
                    and parts[len(dp)] in self.scan["extras"].get(d, {})):
                return "partial"
        return "in"

    def listing(self, rel):
        """Entries of one folder for the Files step, with their state."""
        base = os.path.join(self.share_dir, rel) if rel else self.share_dir
        out_ = []
        try:
            it = list(os.scandir(base))
        except OSError as e:
            raise Fail("Can't open {}: {}".format(rel or "SHARE", e.strerror))
        for e in it:
            r = rel + "/" + e.name if rel else e.name
            if r == "lost+found":
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                size = None if is_dir else e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            out_.append(self.item(r, e.name, is_dir, size))
        for i, a in enumerate(self.adds):
            if a["dest"] == rel:
                b, _ = tree_size(a["src"])
                out_.append({"name": os.path.basename(a["src"].rstrip("/")), "path": None, "dir": os.path.isdir(a["src"]),
                             "size": b, "size_h": hs(b), "state": "in", "added": True, "add_index": i, "src": a["src"]})
        out_.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        return out_

    def item(self, r, name, is_dir, size):
        item = {"name": name, "path": r, "dir": is_dir, "size": size, "size_h": hs(size) if size is not None else "",
                "state": self.dir_state(r) if is_dir else ("in" if self.effective(r, False) else "out"),
                "extra": r in self.files and r not in self.refs, "ref": r in self.refs, "changed": r in self.overrides,
                "trimmed": r in self.gamelists or r in self.cols_trimmed, "empty_collection": r in self.cols_dropped}
        parts = r.split("/")
        if is_dir and parts[0] == "roms" and len(parts) == 2 and name in self.scan["roms"]:
            b = self.scan["roms"][name]["bytes"]
            item["size"], item["size_h"] = b, hs(b)
        return item

    def search(self, q, limit=300):
        """Files and folders anywhere on SHARE whose name contains q, with their state."""
        q = (q or "").strip().casefold()
        if len(q) < 2:
            raise Fail("Type at least 2 letters to search.")
        res, more = [], False
        for dirpath, dirnames, filenames in os.walk(self.share_dir):
            rel_dir = os.path.relpath(dirpath, self.share_dir)
            rel_dir = "" if rel_dir == "." else rel_dir
            if not rel_dir and "lost+found" in dirnames:
                dirnames.remove("lost+found")
            dirnames.sort()
            for name in dirnames + sorted(filenames):
                if q not in name.casefold():
                    continue
                if len(res) >= limit:
                    more = True
                    break
                r = os.path.join(rel_dir, name) if rel_dir else name
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                is_dir = _stat.S_ISDIR(st.st_mode)
                res.append(self.item(r, name, is_dir, None if is_dir else st.st_size))
            if more:
                break
        return res, more

    def changes(self):
        """What the overrides and additions change: excluded paths for the copy rules, the full
        list of individually copied files, and the size difference. Cached."""
        if self._changes is not None:
            return self._changes
        excludes = sorted(k for k, v in self.overrides.items() if v is False)

        def excluded_by_rule(f):
            return any(f == x or f.startswith(x + "/") for x in excludes)

        files_from = set(f for f in self.files if self.effective(f, False))
        gl_excluded = [g for g in self.gamelists if not self.effective(g, False)]
        delta_bytes = delta_count = 0
        roots = sorted(self.overrides)
        tops = [k for k in roots if not any(k != o and k.startswith(o + "/") for o in roots)]
        for top in tops:
            full = os.path.join(self.share_dir, top)
            if os.path.isdir(full) and not os.path.islink(full):
                walk = []
                for dirpath, dirnames, filenames in os.walk(full):
                    relbase = os.path.relpath(dirpath, self.share_dir).replace(os.sep, "/")
                    walk += [(relbase + "/" + n, os.path.join(dirpath, n)) for n in filenames]
                    walk += [(relbase + "/" + n, os.path.join(dirpath, n)) for n in dirnames
                             if os.path.islink(os.path.join(dirpath, n))]
            elif os.path.lexists(full):
                walk = [(top, full)]
            else:
                walk = []
            for f, fp in walk:
                before, after = self.planned(f, False), self.effective(f, False)
                if after and (not before or excluded_by_rule(f)) and f not in self.gamelists:
                    files_from.add(f)
                if before != after:
                    try:
                        size = os.lstat(fp).st_size
                    except OSError:
                        continue
                    delta_bytes += size if after else -size
                    delta_count += 1 if after else -1
        add_bytes = add_count = 0
        for a in self.adds:
            b, c = tree_size(a["src"])
            add_bytes += b
            add_count += c
        self._changes = {"excludes": excludes, "gamelists_excluded": gl_excluded, "files_from": sorted(files_from), "delta_bytes": delta_bytes,
                         "delta_count": delta_count, "adds": self.adds, "add_bytes": add_bytes, "add_count": add_count}
        return self._changes


# ======================================================================
# Destinations, Ventoy and the app-menu shortcut
# ======================================================================
def mount_of(path):
    r = run(["findmnt", "-n", "-o", "SOURCE,TARGET,FSTYPE", "-T", path], check=False)
    parts = r.stdout.split()
    if len(parts) < 3:
        return "", "", ""
    return parts[0].split("[")[0], parts[1], parts[2]


def ventoy_root(folder):
    """If folder is on a Ventoy drive's data partition, return that partition's mount point."""
    dev, target, _ = mount_of(folder)
    if not dev.startswith("/dev/"):
        return None
    disk = disk_of(dev)
    for d in lsblk_tree():
        if d["name"] == disk:
            labels = [(p.get("label") or "").upper() for p in d.get("children") or []]
            if "VTOYEFI" in labels:
                return target
    return target if os.path.isdir(os.path.join(target, "ventoy")) else None


def ventoy_details():
    """Connected Ventoy data partitions, with what identifies them to the user."""
    found = []
    for d in lsblk_tree():
        kids = d.get("children") or []
        is_ventoy = any((p.get("label") or "").upper() == "VTOYEFI" for p in kids)
        for p in kids:
            mp, label = p.get("mountpoint"), (p.get("label") or "")
            if not mp or label.upper() == "VTOYEFI":
                continue
            if is_ventoy or label.lower() == "ventoy" or os.path.isfile(os.path.join(mp, "ventoy", "ventoy.json")):
                model = (d.get("model") or "").strip() or "Unknown model"
                found.append({"root": mp, "node": p["name"], "disk": d["name"], "label": label or "(no label)",
                              "model": model, "size": hs(int(d.get("size") or 0)), "tran": (d.get("tran") or "").upper(),
                              "file": os.path.join(mp, "ventoy", "ventoy.json")})
    return found


def ventoy_drives():
    """Mount points of connected Ventoy data partitions."""
    return [v["root"] for v in ventoy_details()]


PRIVACY_TITLE = "Your image will contain your private settings"
PRIVACY_POINTS = ["Wi-Fi network names and passwords",
                  "logins for RetroAchievements, ScreenScraper and other services",
                  "network shares, server and VPN settings, and SSH keys",
                  "paired Bluetooth controllers and other devices"]
PRIVACY_TEXT = ["Everything in your Batocera drive's settings is copied into the image exactly as it is. "
                "That includes, for example:",
                "Anyone who gets hold of the image, or the USB drive it's on, may be able to read these. "
                "A Ventoy drive is easy to lose, lend out or leave plugged in somewhere.",
                "If you don't want them in the image, start Batocera from your drive first and remove them "
                "(forget Wi-Fi networks, log out of services, unpair devices), then come back and build.",
                "This is the only warning you'll get about this."]
EDIT_PRIVACY_NOTE = ("This image holds your Batocera settings, including any saved Wi-Fi passwords, service logins and "
                     "paired devices, and anyone who boots it or opens the drive can see them. To remove them, boot the "
                     "image in Batocera and forget Wi-Fi networks, log out of services and unpair devices there: "
                     "the changes are saved in the image.")
# seconds without activity (and nothing running) before administrator access is closed
# (B2V_IDLE_LOCK shortens it for testing; it can't be set below 10 seconds)
IDLE_MINUTES = 15
IDLE_LOCK = max(10, int(os.environ.get("B2V_IDLE_LOCK") or IDLE_MINUTES * 60))
IDLE_TEXT = ("Your password is asked for again only because nothing happened for {} minutes, so administrator ".format(IDLE_MINUTES) +
             "access was closed for your security. Nothing else has happened, and nothing was lost.")
AUTH_TEXT = ("To read everything on your Batocera drive, this app needs administrator (root) rights. Some of "
             "Batocera's files can only be read by its own system account, and copying as root keeps every file's "
             "owner and permissions exactly as they are, so Batocera works the same from the image. Your password "
             "is asked once for this session; this app never sees or stores it.")
SPLASH_NOTE = ("On some setups the first Batocera splash (the still image shown for a couple of seconds as it starts) "
               "may look low-res: for example when it's started from Ventoy, or on PCs that boot in legacy BIOS mode. "
               "It's only cosmetic: from the boot video onwards Batocera uses its own drivers, and nothing else "
               "is affected.")


def home_ventoy():
    """The default place for images when no Ventoy drive is plugged in: a Ventoy folder in the home folder
    (created when an image is first built there)."""
    return os.path.join(real_user().pw_dir, "Ventoy")


def default_folder(src, remembered=""):
    """Where to save by default: the folder used last time if it's available now, else a connected Ventoy
    drive, else ~/Ventoy. Never a drive that isn't plugged in."""
    note = ""
    rem = expand_path(remembered) if remembered else ""
    if rem:
        if missing_drive(rem):
            note = ("Last time you saved to {}, but that drive isn't connected. Plug it in to save there "
                    "instead.".format(rem))
        elif os.path.isdir(rem) or not os.path.exists(rem):
            return {"folder": rem, "note": ""}
    ventoy = next((p for p in destinations(src) if p["ventoy"]), None)
    return {"folder": ventoy["folder"] if ventoy else home_ventoy(), "note": note}


def destinations(src):
    res, seen = [], set()
    for d in lsblk_tree():
        for p in [d] + (d.get("children") or []):  # partitions, or a filesystem on the whole device
            mp = p.get("mountpoint")
            if mp and mp not in seen and ventoy_root(mp) == mp:
                seen.add(mp)
                label = p.get("label") or p["name"]
                res.append({"folder": mp, "label": "Ventoy drive" if label.lower() == "ventoy" else "Ventoy drive ({})".format(label),
                            "free": shutil.disk_usage(mp).free, "ventoy": True})
    home = real_user().pw_dir
    if os.path.isdir(home):  # the Ventoy folder in it, created when the image is built
        res.append({"folder": home_ventoy(), "label": "Your home folder", "free": shutil.disk_usage(home).free,
                    "ventoy": False})
    for p in mounted_partitions():
        mp = p["mount"]
        if mp in seen or mp == home or not mp.startswith(("/run/media/", "/media/", "/mnt/")):
            continue
        if src and disk_of(p["node"]) == src.boot_path:
            continue
        if p["label"] in ("BATOCERA", "SHARE", "VTOYEFI") or p["fstype"] in ("vfat", "msdos"):
            continue
        seen.add(mp)
        res.append({"folder": mp, "label": "{} drive".format(p["label"] or p["node"]),
                    "free": shutil.disk_usage(mp).free, "ventoy": False})
    for r in res:
        r["free_h"] = hs(r["free"])
    return res


class DriveMissing(Fail):
    """A folder that doesn't exist because the drive it's on isn't connected."""


def existing_parent(path):
    """The nearest folder above path (or path itself) that exists."""
    top = os.path.abspath(path)
    while not os.path.isdir(top):
        parent = os.path.dirname(top)
        if parent == top:
            break
        top = parent
    return top


def missing_drive(folder):
    """If folder is somewhere drives are mounted (/run/media/<user>/<drive>, /media/..., /mnt/...) but that
    drive isn't mounted, return the drive's mount point (such as /run/media/me/Ventoy); otherwise None.
    Such a folder must never be created: /run is in memory, so an image written there would fill the RAM,
    a folder made under /media or /mnt would land on the system drive, and the real drive would then be
    mounted somewhere else."""
    path = os.path.abspath(folder)
    user = real_user().pw_name
    for root in ("/run/media/" + user, "/media/" + user, "/run/media", "/media", "/mnt"):  # deepest first
        if path.startswith(root + "/"):
            mount = os.path.join(root, os.path.relpath(path, root).split(os.sep)[0])
            return None if os.path.ismount(mount) else mount
    return None


def check_destination(path, src):
    """Validate where the image will be saved. Returns a dict, or raises Fail."""
    path = expand_path(path)
    if not path:
        raise Fail("Choose where to save the image.")
    if os.path.isdir(path):
        path = os.path.join(path, "batocera.img")
    if not path.endswith(".img"):
        path += ".img"
    folder = os.path.dirname(path)
    create = False
    if not os.path.isdir(folder):
        drive = missing_drive(folder)
        if drive:
            raise DriveMissing("The drive \u201c{}\u201d isn't connected, so {} isn't available right now. Plug it in "
                               "and it's picked up automatically, or choose another location.".format(
                                   os.path.basename(drive), folder))
        if os.path.exists(folder):
            raise Fail("{} isn't a folder.".format(folder))
        if folder == "/run" or folder.startswith(("/run/", "/proc/", "/sys/", "/dev/")):
            raise Fail("{} can't be used for an image. Choose a folder in your home, or on a drive.".format(folder))
        create = True  # made when the image is built
    base = existing_parent(folder)
    dev, target, fstype = mount_of(base)
    if src:
        if src.kind == "image" and os.path.realpath(path) == os.path.realpath(src.boot_path):
            raise Fail("That's the source image. Choose another name.")
        if dev.startswith("/dev/") and src.kind == "disk" and disk_of(dev) in (src.boot_path,):
            raise Fail("That folder is on the Batocera drive itself. Choose another drive.")
        if src.share_dev and dev == src.share_dev:
            raise Fail("That folder is on the SHARE partition. Choose another drive.")
        if src.share_dir and os.path.realpath(path).startswith(os.path.realpath(src.share_dir) + os.sep):
            raise Fail("That folder is inside SHARE. Choose somewhere else.")
    if fstype in ("vfat", "msdos", "fat"):
        raise Fail("That drive is FAT32, which can't hold files over 4 GB. Choose another drive.")
    return {"path": path, "folder": folder, "fstype": fstype, "exists": os.path.exists(path),
            "old_bytes": file_bytes(path), "free": shutil.disk_usage(base).free, "ventoy": ventoy_root(base),
            "create": create}


SPACE_MARGIN = 64 * MIB  # room left spare on the drive beyond the image itself


def file_bytes(path):
    """Space a file takes up on its drive (less than its size when it has holes, as images often do)."""
    try:
        if not os.path.isfile(path):
            return 0
        st = os.stat(path)
    except OSError:
        return 0
    return min(st.st_size, st.st_blocks * 512)


def room_for(free, size, old=0):
    """Whether an image of `size` fits where `free` bytes are free, counting `old` bytes freed by replacing an
    existing image of the same name."""
    return free + old >= size + SPACE_MARGIN


def replace_notes(name, both_fit):
    """What happens to an existing image of the same name, for each way of writing."""
    return {"direct": "The old {} is deleted when the build starts, so if the build is stopped or fails, it's "
                      "gone.".format(name),
            "local": ("There's room for both, so the old {} stays on the drive until the new one is completely "
                      "copied, and is replaced then.".format(name) if both_fit else
                      "There isn't room on the drive for both, so the old {} is deleted just before copying. Your new "
                      "image is complete on this computer by then, so if the copy fails you can still copy it "
                      "again.".format(name))}


LAUNCHER_NAME = "batocera-ventoy-builder"


def launcher_paths():
    home = real_user().pw_dir
    data = os.path.join(home, ".local", "share")
    return (os.path.join(data, "applications", LAUNCHER_NAME + ".desktop"),
            os.path.join(data, LAUNCHER_NAME, "batocera_to_img.py"))


def launcher_installed():
    desktop, script = launcher_paths()
    return os.path.exists(desktop) and os.path.exists(script)


def install_launcher():
    desktop, script = launcher_paths()
    user = real_user()
    for d in (os.path.dirname(desktop), os.path.dirname(script)):
        makedirs_as_user(d)  # as root (the terminal version under sudo), ~/.local stays the person's
    if os.path.realpath(SCRIPT) != os.path.realpath(script):
        shutil.copy2(SCRIPT, script)
    os.chmod(script, 0o755)
    with open(desktop, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Batocera to Ventoy\n"
                "GenericName=Batocera Image Builder\n"
                "Comment=Turn a Batocera USB drive into a bootable image for Ventoy\n"
                "Exec=python3 \"{}\"\nIcon=drive-removable-media\nTerminal=false\n"
                "Categories=Utility;System;\nKeywords=batocera;ventoy;retro;emulation;usb;\n".format(script))
    os.chmod(desktop, 0o755)
    if os.geteuid() == 0:
        for p in (desktop, script, os.path.dirname(script)):
            try:
                os.chown(p, user.pw_uid, user.pw_gid)
            except OSError:
                pass
    if shutil.which("update-desktop-database"):
        run(["update-desktop-database", os.path.dirname(desktop)], check=False)
    return desktop


# ======================================================================
# Build worker (runs as root; talks JSON lines on stdin/stdout)
# ======================================================================
class Worker:
    def __init__(self, plan, emit):
        self.plan, self.emit = plan, emit
        self.cancelled = threading.Event()
        self.m = Mounts()
        self.rsync = None
        self.last_progress = 0.0
        self.best = 0
        self.pct = False
        self.files = None   # [copied, total] while copying files
        self.rate = RateMeter()
        self.plock = threading.Lock()
        self.issues = list(plan.get("issues") or [])  # problems for the summary, starting with those found before
        self.t0 = time.time()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def add_issue(self, level, stage, text, detail=""):
        """Note a problem for the summary on the Done page, and show the first ones as they happen."""
        if len(self.issues) < 5000:
            self.issues.append(issue(level, stage, text, detail))
        shown = sum(1 for x in self.issues if x["stage"] not in ("Scanning your drive", "Reading game lists"))
        if shown <= 30:
            self.emit(t="info", level="warn", text=text)
        elif shown == 31:
            self.emit(t="info", level="warn", text="More problems: they're all listed when the build finishes.")

    def rsync_problems(self, rc, err, strip, stage):
        """rsync codes 23 and 24: some files couldn't be read or copied (no permission, a read error
        on a failing stick) or disappeared during the copy. Everything else was copied, so list what's
        missing rather than throwing the whole image away."""
        found = 0
        for line in err.splitlines():
            line = line.strip()
            if not line or line.startswith(("rsync error:", "rsync warning:")):
                continue
            m = re.search(r'"([^"]+)"', line)
            path = m.group(1) if m else ""
            for pre in strip:
                if pre and path.startswith(pre.rstrip("/") + "/"):
                    path = path[len(pre.rstrip("/")) + 1:]
            why = re.search(r":\s*([^:()]+?)\s*\(\d+\)\s*$", line)
            why = " ({})".format(why.group(1)) if why else ""
            if "vanished" in line:
                self.add_issue("error", stage, "{} disappeared from your drive while it was being copied, so it "
                               "isn't in the image".format(path or "A file"), line)
            elif path and re.search(r"set_acl|xattr|chown|utime|set times|chmod|lchown", line):
                self.add_issue("warn", stage, "Copied {}, but couldn't keep all its file details (permissions, dates or attributes){}".format(path, why), line)
            elif path:
                self.add_issue("error", stage, "Couldn't copy {}{}: it isn't in the image".format(path, why), line)
            else:
                self.add_issue("warn", stage, line)
            found += 1
        if not found:
            self.add_issue("error", stage, "Some files couldn't be copied (rsync code {}).".format(rc), err[-2000:])

    def cancel(self):
        self.cancelled.set()
        if self.rsync:
            stop_group(self.rsync)

    def progress(self, done, total, force=False, files=None):
        now = time.time()
        with self.plock:
            if done < self.best and not force:
                done = self.best
            self.best = done
            if files is not None and self.files:
                self.files[0] = max(self.files[0], min(files, self.files[1]))
            rate = None if self.pct else self.rate.add(done)
            if force or now - self.last_progress >= 0.2:
                self.last_progress = now
                self.emit(t="progress", done=int(done), total=int(total), pct=self.pct, rate=rate,
                          files=list(self.files) if self.files else None)

    def reset_progress(self, total, pct=False, files=None):
        with self.plock:
            self.best = 0
            self.pct = pct
            self.rate.reset()
            self.files = [0, files] if files is not None else None
        self.progress(0, total, force=True)

    def dry_run_files(self, cmd, src_root):
        """Ask rsync what it would copy, and count the regular files, as its own count does
        (hard links once). Returns (count, set of names) or (None, None) if it can't tell."""
        self.rsync = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                      env=dict(os.environ, LC_ALL="C"), start_new_session=True)
        try:
            data = self.rsync.stdout.read()
        except BaseException:
            stop_group(self.rsync)
            raise
        rc = self.rsync.wait()
        self.rsync = None
        self.check()
        if rc != 0:
            return None, None
        names, seen, n = set(), set(), 0
        root = os.fsencode(src_root)
        for name in data.split(b"\n"):
            if not name or name.endswith(b"/"):
                continue
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if _stat_isreg(st.st_mode):
                names.add(name)
                if (st.st_dev, st.st_ino) not in seen:
                    seen.add((st.st_dev, st.st_ino))
                    n += 1
        return n, names

    def unmount_all(self, node):
        for _ in range(10):
            targets = run(["findmnt", "-rn", "-o", "TARGET", "-S", node], check=False).stdout.split()
            if not targets:
                return
            if run(["umount", targets[0]], check=False).returncode != 0:
                raise Fail("{} is in use. Close any windows or programs using it, then try again.".format(targets[0]))
            self.emit(t="info", level="ok", text="Unmounted " + targets[0])

    def open_share(self):
        sh = self.plan["source"]["share"]
        if sh["kind"] == "dir":
            if not os.path.isdir(sh["path"]):
                raise Fail("SHARE folder not found: " + sh["path"])
            return sh["path"], None
        if sh["kind"] == "image":
            dev = self.m.loop(self.plan["source"]["boot"]["path"], sh["offset"], sh["bytes"], readonly=True)
        else:
            dev = sh["dev"]
            self.unmount_all(dev)
        target = self.m.tempdir()
        self.m.mount(dev, target, readonly=True)
        return target, dev

    def copy_boot(self, total):
        src = self.plan["source"]["boot"]["path"]
        done = 0
        with open(src, "rb", buffering=0) as fin, open(self.plan["output"], "wb") as fout:
            while done < total:
                self.check()
                buf = fin.read(min(4 * MIB, total - done))
                if not buf:
                    raise Fail("The drive ended early while copying.")
                fout.write(buf)
                done += len(buf)
                self.progress(done, total)
            fout.flush()
            os.fsync(fout.fileno())
        self.progress(total, total, force=True)

    def partition(self):
        boot = self.plan["source"]["boot"]
        start = self.plan["share_start"]
        dump = out(["sfdisk", "-d", boot["path"]])
        label = re.search(r"^label:\s*(\S+)", dump, re.M)
        label = label.group(1) if label else "dos"
        lines, reused = [], False
        for line in dump.splitlines():
            if line.startswith("last-lba"):
                continue
            part = parse_dump(line)
            if part:
                p = part[0]
                if p["start"] == start:
                    line = re.sub(r"size=\s*\d+,\s*", "", line)  # SHARE fills the rest
                    reused = True
                elif p["start"] > boot["start"]:
                    continue
            lines.append(line)
        if not reused:
            lines.append("start={}, type={}".format(start, GPT_LINUX if label == "gpt" else "83"))
        cmd = ["sfdisk", "-q"]
        if "--wipe-partitions" in run(["sfdisk", "--help"], check=False).stdout:
            cmd += ["--wipe", "never", "--wipe-partitions", "never"]
        r = run(cmd + [self.plan["output"]], check=False, input_text="\n".join(lines) + "\n")
        if r.returncode != 0:
            raise Fail("Writing the partition table failed:\n" + r.stderr.strip())
        new = next((p for p in parse_dump(out(["sfdisk", "-d", self.plan["output"]])) if p["start"] == start), None)
        if not new:
            raise Fail("The new SHARE partition wasn't created.")
        self.emit(t="info", level="ok", text="Partition table written inside {} (SHARE is {})".format(
            os.path.basename(self.plan["output"]), hs(new["size"] * 512)))
        return new

    def mkfs(self, share_dev, dev):
        base = ["mkfs.ext4", "-q", "-F", "-m", "0", "-N", str(self.plan["inodes"]), "-L", "SHARE"]
        sh = self.plan["source"]["share"]
        if share_dev and sh.get("fstype") == "ext4":
            head = run(["dumpe2fs", "-h", share_dev], check=False).stdout
            m = re.search(r"^Filesystem features:\s*(.*)$", head, re.M)
            u = re.search(r"^Filesystem UUID:\s*(\S+)", head, re.M)
            i = re.search(r"^Inode size:\s*(\d+)", head, re.M)
            feats = [f for f in (m.group(1).split() if m else []) if f not in
                     ("needs_recovery", "orphan_present", "recover", "shared_blocks", "journal_dev", "snapshot_bitmap")]
            if u and i and "has_journal" in feats and "extent" in feats:
                r = run(base + ["-U", u.group(1), "-O", "none," + ",".join(feats), "-I", i.group(1), dev], check=False)
                if r.returncode == 0:
                    self.emit(t="info", level="ok", text="SHARE formatted as ext4, matching your drive's settings")
                    return
                self.emit(t="info", level="warn",
                          text="This PC's ext4 tools are older than your drive's settings; using standard ext4 settings.")
        run(base + [dev])
        self.emit(t="info", level="ok", text="SHARE formatted as ext4")

    def watch_used(self, target, offset, total, stop):
        """Report progress from how much data has landed in the new SHARE, so the bar
        keeps moving even while rsync is quiet (building its file list, big files)."""
        base = None
        while not stop.wait(0.5):
            try:
                st = os.statvfs(target)
            except OSError:
                continue
            used = (st.f_blocks - st.f_bfree) * st.f_frsize
            if base is None:
                base = used
                continue
            self.progress(offset + min(used - base, int((total - offset) * 0.99)), total)

    def rsync_run_plain(self, args, offset, total, target=None, files_offset=None, strip=(), stage="Copying"):
        self._rsync(["rsync", "--info=progress2", "--no-inc-recursive"] + args, offset, total, target, files_offset,
                    strip, stage)

    def rsync_base(self):
        cmd = ["rsync", "-aH", "--numeric-ids"]
        if self.plan["source"]["share"].get("fstype") in ("ext4", "btrfs", "xfs"):
            cmd[1] = "-aHAX"
        return cmd

    def rsync_run(self, args, offset, total, target=None, files_offset=None, strip=(), stage="Copying"):
        self._rsync(self.rsync_base() + ["--info=progress2", "--no-inc-recursive"] + args, offset, total, target,
                    files_offset, strip, stage)

    def _rsync(self, cmd, offset, total, target=None, files_offset=None, strip=(), stage="Copying"):
        cmd = cmd[:1] + rsync_live_args() + cmd[1:]
        counter = FileCounter()
        stop = threading.Event()
        if target:
            threading.Thread(target=self.watch_used, args=(target, offset, total, stop), daemon=True).start()
        with tempfile.TemporaryFile() as errf:
            self.rsync = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, stdin=subprocess.DEVNULL,
                                          env=dict(os.environ, LC_ALL="C"), start_new_session=True)
            buf = b""
            try:
                while True:
                    chunk = os.read(self.rsync.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    buf += chunk
                    pieces = re.split(rb"[\r\n]", buf)
                    buf = pieces.pop()
                    for piece in pieces:
                        if counter.feed(piece):
                            if files_offset is not None and piece[:2] == b">f":
                                self.progress(self.best, total, files=files_offset + counter.done)
                            continue
                        m = re.match(rb"^\s*([\d,]+)\s+\d+%", piece)
                        if m:
                            self.progress(offset + int(m.group(1).replace(b",", b"")), total,
                                          files=None if files_offset is None else files_offset + counter.done)
            except BaseException:
                stop_group(self.rsync)
                raise
            finally:
                stop.set()
            rc = self.rsync.wait()
            self.rsync = None
            self.check()
            errf.seek(0)
            err = errf.read().decode("utf-8", "replace").strip()
        if rc in (23, 24):  # partial transfer: some files couldn't be read or copied, the rest are in
            self.rsync_problems(rc, err, list(strip) + ([target] if target else []), stage)
        elif rc != 0:
            raise Fail("Copying failed (rsync code {}):\n{}".format(rc, "\n".join(err.splitlines()[-15:])))

    def fsck(self, dev):
        """e2fsck -n with a progress bar (its -C option reports pass, current and maximum)."""
        self.reset_progress(1000, pct=True)
        proc = subprocess.Popen(["e2fsck", "-f", "-n", "-C", "1", dev], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=dict(os.environ, LC_ALL="C"))
        text = []
        buf = b""
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            buf += chunk
            lines = re.split(rb"[\r\n]", buf)
            buf = lines.pop()
            for line in lines:
                m = re.match(rb"^(\d) (\d+) (\d+) ", line)
                if m:
                    pas, cur, mx = int(m.group(1)), int(m.group(2)), max(int(m.group(3)), 1)
                    self.progress(int(((pas - 1) + min(cur / mx, 1)) * 200), 1000)
                elif line.strip():
                    text.append(line.decode("utf-8", "replace"))
        rc = proc.wait()
        self.progress(1000, 1000, force=True)
        return subprocess.CompletedProcess(proc.args, rc, "\n".join(text), "")

    def build(self):
        p = self.plan
        if os.geteuid() != 0:
            raise Fail("The build must run as root.")
        if not p["output"].endswith(".img") or os.path.realpath(p["output"]).startswith("/dev/"):
            raise Fail("Refusing to write to " + p["output"])
        boot = p["source"]["boot"]
        base = 6 if p.get("verify") else 5  # stages of the build itself
        final = p.get("final")  # built on this computer, then copied here
        steps = base + ((2 if p.get("verify") else 1) if final else 0)
        self.emit(t="stage", n=1, of=steps, text="Preparing the Batocera drive")
        if boot.get("part"):
            self.unmount_all(boot["part"])
        old, share_dev = self.open_share()
        self.emit(t="info", level="ok", text="SHARE opened read-only")
        self.check()

        name = os.path.basename(p["output"])
        self.emit(t="stage", n=2, of=steps, text="Copying the BATOCERA system partition into " + name)
        self.emit(t="info", level="ok", text="Everything is written into {}, an ordinary file: the partitions of the drive "
                                             "it's saved on aren't touched".format(name))
        self.reset_progress(p["share_start"] * 512)
        self.m.partial = p["output"]
        if os.path.exists(p["output"]):
            os.remove(p["output"])
        self.copy_boot(p["share_start"] * 512)
        self.check()

        self.emit(t="stage", n=3, of=steps, text="Creating the SHARE partition inside " + name)
        self.extend(p["output"], p["size"])
        self.check()
        new = self.partition()
        dev = self.m.loop(p["output"], new["start"] * 512, new["size"] * 512, readonly=False)
        self.mkfs(share_dev, dev)
        target = self.m.tempdir()
        self.m.mount(dev, target, readonly=False)
        self.check()

        self.emit(t="stage", n=4, of=steps, text="Copying games, saves and settings")
        total = p["pass1_bytes"] + p["pass2_bytes"] + p.get("add_bytes", 0)
        self.emit(t="note", text="Counting the files to copy...")
        n1, names1 = self.dry_run_files(self.rsync_base() + ["-n", "--out-format=%n"] + p["filters"]
                                        + [old + "/", target + "/"], old)
        n2 = 0
        for f in p["files_from"]:
            rel = f.lstrip("/").encode("utf-8", "surrogateescape")
            try:
                if names1 is not None and rel not in names1 and _stat_isreg(os.lstat(os.path.join(os.fsencode(old), rel)).st_mode):
                    n2 += 1
            except OSError:
                pass
        n3 = sum(count_files(a["src"]) for a in p.get("adds") or [])
        nfiles = None if n1 is None else n1 + n2 + n3
        self.emit(t="note", text="Copying games, saves and settings")
        self.reset_progress(total, files=nfiles)
        self.rsync_run(p["filters"] + [old + "/", target + "/"], 0, total, target, files_offset=0,
                       strip=[old], stage="Copying games, saves and settings")
        if p["files_from"]:
            with tempfile.NamedTemporaryFile("wb", delete=False) as lst:
                lst.write(b"\0".join(f.encode("utf-8", "surrogateescape") for f in p["files_from"]) + b"\0")
            try:
                self.rsync_run(["--from0", "--files-from=" + lst.name, old + "/", target + "/"],
                               p["pass1_bytes"], total, target, files_offset=n1,
                               strip=[old], stage="Copying picked games and artwork")
            finally:
                os.remove(lst.name)
        for rel, text in p["gamelists"].items():
            dest = os.path.join(target, rel)
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(text)
                os.chmod(dest, 0o644)
            except OSError as e:
                self.add_issue("error", "Writing game lists", "Couldn't write the trimmed game list {} ({})".format(
                    rel, e.strerror or e))
        if p["gamelists"]:
            self.emit(t="info", level="ok", text="Wrote {} trimmed game list(s)".format(len(p["gamelists"])))
        for rel, text in (p.get("collections") or {}).items():
            dest = os.path.join(target, rel)
            if os.path.isfile(dest):
                try:
                    with open(dest, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                        f.write(text)
                except OSError as e:
                    self.add_issue("error", "Writing collections", "Couldn't write the trimmed collection {} ({}): it "
                                   "may list games that aren't in the image".format(rel, e.strerror or e))
        if p.get("collections") or p.get("collections_dropped"):
            self.emit(t="info", level="ok", text="Collections: {} trimmed to the games in the image, {} left out (none of their games are in it)".format(
                len(p.get("collections") or {}), p.get("collections_dropped", 0)))
        adds = p.get("adds") or []
        if adds:
            uid = p["owner"][0]
            gids = user_groups(uid) | {p["owner"][1]}
            offset = p["pass1_bytes"] + p["pass2_bytes"]
            foff = None if n1 is None else n1 + n2
            added = 0
            for a in adds:
                self.check()
                if not os.path.exists(a["src"]):
                    self.add_issue("error", "Adding files from your computer", "{} isn't there any more, so it wasn't "
                                   "added".format(a["src"]))
                    continue
                dest = safe_join(target, a["dest"])
                os.makedirs(dest, exist_ok=True)
                src_arg = a["src"].rstrip("/")
                self.rsync_run_plain(["-rlt", src_arg, dest + "/"], offset, total, target, files_offset=foff,
                                     stage="Adding files from your computer")
                added += 1
                offset += tree_size(a["src"])[0]
                if foff is not None:
                    foff += count_files(a["src"])
            if added:
                self.emit(t="info", level="ok", text="Added {} item{} from your computer".format(added, "" if added == 1 else "s"))
        if self.files:
            self.files[0] = self.files[1]
        self.progress(total, total, force=True)
        os.sync()
        checked = None
        if p.get("verify"):
            self.emit(t="stage", n=5, of=steps, text="Checking the copy against your drive")
            checked = self.verify(old, target, adds, set(p["gamelists"]) | set(p.get("collections") or {}))
            if checked["bad_count"]:
                self.emit(t="info", level="warn", text="{} of {} files didn't match your drive: {}{}".format(
                    checked["bad_count"], checked["checked"] + checked["bad_count"], ", ".join(checked["bad"][:5]),
                    "..." if checked["bad_count"] > 5 else ""))
            else:
                self.emit(t="info", level="ok", text="Copy checked: all {:,} files match your drive".format(checked["checked"]))
        self.m.umount(target)

        self.emit(t="stage", n=base, of=steps, text="Checking the new image")
        r = self.fsck(dev)
        if r.returncode == 0:
            self.emit(t="info", level="ok", text="Filesystem check passed")
        else:
            self.add_issue("error", "Checking the new image", "The filesystem check found problems in the new image. "
                           "Build it again before relying on it.", r.stdout.strip()[-3000:])
        try:
            os.chown(p["output"], p["owner"][0], p["owner"][1])
        except OSError:
            pass
        self.m.partial = None  # the image is complete: it's kept, whatever happens next
        self.m.cleanup()
        stats = {"files": nfiles, "bytes": total, "seconds": round(time.time() - self.t0), "fsck": r.returncode == 0}
        if final:
            self.write_sidecar(p["output"], final)
            if not self.copy_image(p["output"], final, p.get("verify"), base + 1, steps,
                                   extra={"verify": checked, "issues": self.issues, "stats": stats, "size": p["size"]}):
                return
            stats["seconds"] = round(time.time() - self.t0)
        self.emit(t="done", path=final or p["output"], size=p["size"], verify=checked, issues=self.issues,
                  stats=stats, local=bool(final))

    def extend(self, path, size):
        """Grow the image to its full size. Most Linux filesystems store the empty space for free, but
        exFAT (a Ventoy drive's usual format) and FAT have to write all of it, which takes minutes on a
        USB drive. Then it's written here, with real progress, rather than hidden inside mkfs where the
        build would look stuck."""
        cur = os.path.getsize(path)
        if cur >= size:
            return
        if sparse_ok(os.path.dirname(os.path.abspath(path))):
            os.truncate(path, size)
            return
        name = os.path.basename(path)
        self.emit(t="info", level="ok", text="This drive can't skip empty space, so the {} of empty space for the SHARE "
                  "partition is written into {} first".format(hs(size - cur), name))
        self.emit(t="note", text="Writing the SHARE partition's empty space into " + name)
        total = size - cur
        self.reset_progress(total)
        zero = memoryview(bytes(8 * MIB))
        done = 0
        with open(path, "r+b", buffering=0) as f:
            f.seek(cur)
            while done < total:
                self.check()
                n = min(len(zero), total - done)
                f.write(zero[:n])
                done += n
                self.progress(done, total)
            os.fsync(f.fileno())
        self.progress(total, total, force=True)
        self.emit(t="note", text="Formatting the SHARE partition inside " + name, clear=True)

    def write_sidecar(self, local, final):
        """Note where a locally built image is meant to go, so it can be found and offered again later."""
        try:
            with open(local + ".json", "w") as f:
                json.dump({"final": final, "built": int(time.time()), "verify": bool(self.plan.get("verify"))}, f)
            os.chown(local + ".json", self.plan["owner"][0], self.plan["owner"][1])
        except OSError:
            pass

    def copy_image(self, src, dst, verify, n, of, extra=None):
        """Copy a finished image to the drive: into dst + '.partial', then renamed, so an existing image is
        only replaced once the new copy is complete, and a failed copy leaves nothing behind on the drive.
        The local image is removed only after a successful copy. Returns True on success."""
        tmp = dst + ".partial"
        size = os.path.getsize(src)
        folder = os.path.dirname(os.path.abspath(dst))
        try:
            self.emit(t="stage", n=n, of=of, text="Copying the image to the drive")
            if not os.path.isdir(folder):
                raise Fail("The folder {} isn't there any more. Is the drive plugged in?".format(folder))
            if os.path.exists(tmp):  # left from an earlier copy that was interrupted
                os.remove(tmp)
            old = file_bytes(dst)
            free = shutil.disk_usage(folder).free
            if not room_for(free, size):
                if old and room_for(free, size, old):
                    os.remove(dst)  # not room for both: the old image goes first
                    self.emit(t="info", level="warn", text="There isn't room on the drive for both, so the old {} was "
                              "deleted before copying. The new image stays on this computer until the copy is "
                              "complete".format(os.path.basename(dst)))
                else:
                    raise Fail("Not enough free space on the drive: {} is needed, {} is free{}. Free up space on the drive "
                               "(for example by deleting files you no longer need), then copy it again.".format(
                        hs(size + SPACE_MARGIN), hs(free),
                        " (and replacing {} would free only {})".format(os.path.basename(dst), hs(old)) if old else ""))
            skip = sparse_ok(folder)
            self.reset_progress(size)
            zero = bytes(8 * MIB)
            done = 0
            with open(src, "rb") as fin, open(tmp, "wb") as fout:
                while True:
                    self.check()
                    buf = fin.read(8 * MIB)
                    if not buf:
                        break
                    if skip and buf == zero[:len(buf)]:
                        fout.seek(len(buf), os.SEEK_CUR)
                    else:
                        fout.write(buf)
                    done += len(buf)
                    self.progress(done, size)
                fout.truncate(size)
                fout.flush()
                self.emit(t="note", text="Making sure everything is written to the drive")
                os.fsync(fout.fileno())
            self.progress(size, size, force=True)
            if verify:
                self.emit(t="stage", n=n + 1, of=of, text="Checking the image on the drive")
                drop_caches(tmp)
                self.reset_progress(size)
                done = 0
                with open(src, "rb") as a, open(tmp, "rb") as b:
                    while True:
                        self.check()
                        x, y = a.read(8 * MIB), b.read(8 * MIB)
                        if x != y:
                            raise Fail("The copy on the drive doesn't match the image built on this computer. The "
                                       "drive, USB port or cable may be faulty.")
                        if not x:
                            break
                        done += len(x)
                        self.progress(done, size)
            os.replace(tmp, dst)
            try:
                os.chown(dst, self.plan["owner"][0], self.plan["owner"][1])
            except OSError:
                pass
            os.sync()
            remove_local_build(src)
            return True
        except (Cancelled, KeyboardInterrupt, Fail, OSError) as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            if isinstance(e, (Cancelled, KeyboardInterrupt)):
                text = "Copying to the drive was stopped."
            elif isinstance(e, OSError):
                text = "Copying to the drive failed: {}.".format(e.strerror or e)
            else:
                text = str(e)
            info_ = dict(extra or {})  # what the build found, so the summary can be shown after a retry
            info_.update(local=src, final=dst, text=text, size=size, size_h=hs(size),
                         cancelled=isinstance(e, (Cancelled, KeyboardInterrupt)))
            self.emit(t="copy_failed", **info_)
            return False

    def copy_only(self):
        """Copy a locally built image to its drive (trying again after a failed copy)."""
        p = self.plan
        if not in_local_builds(p["output"]):
            raise Fail("That image isn't in the folder for images built on this computer.")
        if self.copy_image(p["output"], p["final"], p.get("verify"), 1, 2 if p.get("verify") else 1):
            self.emit(t="copied", path=p["final"], size=os.path.getsize(p["final"]))

    def verify_only(self):
        """Check an image that was just built against the drive, when the copy check was left unticked."""
        p = self.plan
        if os.geteuid() != 0:
            raise Fail("Checking the copy must run as root.")
        if not os.path.isfile(p["output"]):
            raise Fail("The image isn't at {} any more.".format(p["output"]))
        self.emit(t="stage", n=1, of=2, text="Opening your Batocera drive and the image")
        old, _ = self.open_share()
        start, size = find_share_partition(p["output"])
        dev = self.m.loop(p["output"], start, size, readonly=True)
        target = self.m.tempdir()
        self.m.mount(dev, target, readonly=True)
        self.check()
        self.emit(t="stage", n=2, of=2, text="Checking the copy against your drive")
        checked = self.verify(old, target, p.get("adds") or [], set(p.get("gamelists") or {}) | set(p.get("collections") or {}))
        self.m.cleanup()
        self.emit(t="verified", verify=checked)

    def verify(self, old, target, adds, skip):
        """Read every copied file back from the new image and compare it, byte for byte, with the
        original. Cached copies are dropped first, so this checks what's really on the disk."""
        add_roots = []
        for a in adds:
            name = os.path.basename(a["src"].rstrip("/"))
            add_roots.append((os.path.join(a["dest"], name) if a["dest"] else name, a["src"].rstrip("/")))
        pairs, total, written = [], 0, 0
        for dirpath, dirnames, filenames in os.walk(target):
            if dirpath == target and "lost+found" in dirnames:
                dirnames.remove("lost+found")
            for f in filenames:
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, target)
                if rel in skip:  # game lists written for the image, not copied
                    written += 1
                    continue
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not _stat_isreg(st.st_mode):
                    continue
                src = None
                for root_rel, src_root in reversed(add_roots):  # added files were copied last, so they win
                    if rel == root_rel or rel.startswith(root_rel + "/"):
                        src = src_root + rel[len(root_rel):]
                        break
                pairs.append((rel, full, src or os.path.join(old, rel), st.st_size))
                total += st.st_size
        try:
            with open("/proc/sys/vm/drop_caches", "w") as f:
                f.write("1\n")
        except OSError:
            pass
        drop = getattr(os, "posix_fadvise", None)

        def forget(fobj):
            if drop:
                try:
                    drop(fobj.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                except OSError:
                    pass
        try:
            with open(self.plan["output"], "rb") as img:
                forget(img)
        except OSError:
            pass
        self.reset_progress(total, files=len(pairs))
        bad, skipped, done, n = [], 0, 0, 0
        for rel, full, src, size in pairs:
            self.check()
            same, start = True, done
            try:
                with open(full, "rb") as a, open(src, "rb") as b:
                    forget(a)
                    forget(b)
                    while True:
                        x, y = a.read(1 << 20), b.read(1 << 20)
                        if x != y:
                            same = False
                            break
                        if not x:
                            break
                        done += len(x)
                        self.progress(done, total)
            except OSError:
                skipped += 1
                done = start + size
                continue
            done = start + size
            if same:
                n += 1
            else:
                bad.append(rel)
            self.progress(done, total, files=n + len(bad))
        self.progress(total, total, force=True)
        return {"checked": n, "bytes": total, "bad": bad[:50], "bad_count": len(bad), "skipped": skipped,
                "written": written}


# ----------------------------------------------------------------------
# Helpers for working as root on the person's behalf. Root reads and writes anything (anyone who boots
# the image in Batocera could too); what's created for the person is given to them.
# ----------------------------------------------------------------------
import stat as _stat


def user_groups(uid):
    try:
        pw = pwd.getpwuid(uid)
        return set(os.getgrouplist(pw.pw_name, pw.pw_gid))
    except (KeyError, OSError):
        return set()


def chown_tree(path, uid, gid):
    """Give a file or folder (and everything in it) to the user. Links themselves, never followed."""
    if not os.path.lexists(path):
        return
    todo = [path]
    if os.path.isdir(path) and not os.path.islink(path):
        for dirpath, dirnames, filenames in os.walk(path):
            todo += [os.path.join(dirpath, x) for x in dirnames + filenames]
    for n in todo:
        try:
            os.lchown(n, uid, gid)
        except OSError:
            pass


def make_user_dir(path, uid, gids, gid):
    """Create a folder (as root, anywhere), giving any new folders to the person. Returns its real path."""
    if missing_drive(path):
        raise Fail("The drive for {} isn't connected. Plug it in, or choose another folder.".format(path))
    path = os.path.realpath(path)
    top = path
    while not os.path.exists(top):
        top = os.path.dirname(top)
    if not os.path.isdir(top):
        raise Fail("{} isn't a folder.".format(top))
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        new, p = [], path
        while p != top:
            new.append(p)
            p = os.path.dirname(p)
        for n in new:
            try:
                os.lchown(n, uid, gid)
            except OSError:
                pass
    return path


def unique_path(path):
    """path, or 'name (2).zip', 'name (3).zip'... if it's taken: a backup never replaces another."""
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path) if not os.path.isdir(path) else (path, "")
    n = 2
    while os.path.lexists("{} ({}){}".format(stem, n, ext)):
        n += 1
    return "{} ({}){}".format(stem, n, ext)


def zip_folder(src, zpath, arcroot, progress=None, cancelled=None):
    """Zip a folder into zpath (shortcut links are skipped), then read it back to check it.
    Returns (files, bytes, links skipped). A partial zip is removed if anything goes wrong."""
    import zipfile
    files = []
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames.sort()
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            files.append((full, st))
    total = sum(st.st_size for full, st in files if _stat_isreg(st.st_mode))
    done = n = links = 0
    kw = {"compresslevel": 1} if sys.version_info >= (3, 7) else {}
    if os.path.lexists(zpath):
        raise Fail("{} already exists, so it wasn't replaced.".format(zpath))
    try:
        with zipfile.ZipFile(zpath, "x", zipfile.ZIP_DEFLATED, allowZip64=True, **kw) as z:
            for full, st in files:
                if cancelled is not None and cancelled.is_set():
                    raise Cancelled()
                if not _stat_isreg(st.st_mode):
                    links += 1
                    continue
                z.write(full, os.path.join(arcroot, os.path.relpath(full, src)))
                done += st.st_size
                n += 1
                if progress:
                    progress(done, total, n, len(files) - links)
        if progress:
            progress(total, total, n, n)
        with zipfile.ZipFile(zpath) as z:  # read it all back: a backup that can't be opened is no backup
            bad = z.testzip()
        if bad:
            raise Fail("The backup {} couldn't be read back ({} is damaged). Nothing was changed.".format(zpath, bad))
    except BaseException:
        try:
            os.remove(zpath)
        except OSError:
            pass
        raise
    return n, total, links


def safe_join(root, rel):
    """root/rel, refusing anything that would land outside root (.., or a link pointing out)."""
    rel = (rel or "").strip("/")
    full = os.path.realpath(os.path.join(root, rel))
    root_r = os.path.realpath(root)
    if full != root_r and not full.startswith(root_r + os.sep):
        raise Fail("That path is outside the image.")
    return full


def stop_group(proc):
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        time.sleep(0.5)
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # any helper processes still in the group
        except OSError:
            pass
        return


def worker_main():
    lock = threading.Lock()

    def emit(**kw):
        with lock:
            sys.stdout.write(json.dumps(kw) + "\n")
            sys.stdout.flush()

    line = sys.stdin.readline()
    try:
        plan = json.loads(line)
    except ValueError:
        emit(t="error", text="No build plan received.")
        return 2
    w = Worker(plan, emit)

    def watch_stdin():
        for msg in sys.stdin:
            if msg.strip() == "cancel":
                break
        w.cancel()  # "cancel", or the front end went away
    threading.Thread(target=watch_stdin, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *a: w.cancel())
    signal.signal(signal.SIGINT, lambda *a: w.cancel())  # Ctrl+C in the terminal reaches us too: stop cleanly
    try:
        mode = plan.get("mode")
        w.verify_only() if mode == "verify" else w.copy_only() if mode == "copy" else w.build()
        return 0
    except (Cancelled, KeyboardInterrupt):
        if w.rsync:
            stop_group(w.rsync)
        removed = w.m.cleanup()
        emit(t="cancelled", removed=removed)
        return 130
    except Fail as e:
        removed = w.m.cleanup()
        emit(t="error", text=str(e), removed=removed)
        return 1
    except Exception as e:  # unexpected: report it rather than leave things mounted
        removed = w.m.cleanup()
        emit(t="error", text="Unexpected error: {!r}".format(e), removed=removed)
        return 1


class WorkerRun:
    """Starts the build as root (sudo/doas in a terminal, pkexec in the GUI) and reads its events."""

    def __init__(self, plan, gui):
        self.plan = plan
        cmd = elevate_prefix(gui) + [sys.executable, SCRIPT, "--worker"]
        if cmd[0] == "sudo":
            cmd[1:1] = ["-p", "  Password for %u (needed to read and write disks): "]
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                                     universal_newlines=True, bufsize=1)
        self.proc.stdin.write(json.dumps(plan) + "\n")
        self.proc.stdin.flush()

    def events(self):
        final = False
        for line in self.proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                final = final or ev.get("t") in ("done", "verified", "copied", "copy_failed", "error", "cancelled")
                yield ev
        rc = self.proc.wait()
        if final:
            return
        if rc in (1, 126, 127) and not self.crashed():
            yield {"t": "error", "text": "The password request was cancelled or refused, so nothing was built."}
        else:
            self.err.seek(0)
            msg = self.err.read().decode("utf-8", "replace").strip()
            yield {"t": "error", "text": "The build stopped unexpectedly (code {}). {}".format(rc, msg[-800:])}

    def crashed(self):
        self.err.seek(0)
        return b"Traceback" in self.err.read()

    def cancel(self):
        try:
            self.proc.stdin.write("cancel\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass


# ======================================================================
# Editing an existing image (runs as root; JSON requests on stdin, replies on stdout)
# ======================================================================
def find_partition(path, label):
    """(start_bytes, size_bytes) of the partition with this label inside a Batocera image, or raise Fail."""
    r = run(["sfdisk", "-d", path], check=False)
    if r.returncode != 0:
        raise Fail("{} doesn't look like a disk image (no partition table).".format(path))
    for p in parse_dump(r.stdout):
        found = run(["blkid", "-p", "-O", str(p["start"] * 512), "-s", "LABEL", "-o", "value", path],
                    check=False).stdout.strip()
        if found == label:
            return p["start"] * 512, p["size"] * 512
    raise Fail("{} isn't a Batocera image: there's no {} partition in it.".format(os.path.basename(path), label))


def find_share_partition(path):
    """(start_bytes, size_bytes) of the SHARE partition inside a Batocera image, or raise Fail."""
    return find_partition(path, "SHARE")


class Editor:
    def __init__(self, req, emit):
        self.emit = emit
        self.image = os.path.realpath(req.get("image") or "")
        self.uid = int(req.get("uid", 0))
        self.gids = user_groups(self.uid) | {int(req.get("gid", 0))}
        self.m = Mounts()
        self.root = self.dev = None
        self.proc = None
        self.cancelled = threading.Event()
        self.last = 0.0

    def open(self):
        if os.geteuid() != 0:
            raise Fail("Editing an image must run as root.")
        if not os.path.isfile(self.image):
            raise Fail("Image not found: " + self.image)
        busy = run(["losetup", "-j", self.image], check=False).stdout.strip()
        if busy:
            raise Fail("That image is already in use (attached as {}). Close whatever is using it first."
                       .format(busy.split(":")[0]))
        self.attach()
        self.root = self.m.tempdir()
        self.m.mount(self.dev, self.root, readonly=False)
        return self.info()

    def attach(self):
        """Attach SHARE as a loop device, using the partition table as it is now."""
        self.start, size = find_share_partition(self.image)
        self.dev = self.m.loop(self.image, self.start, size, readonly=False)
        return self.dev

    def detach(self):
        if self.dev:
            self.m.unloop(self.dev)
            self.dev = None

    def stage(self, rid, text):
        self.emit(t="stage", id=rid, text=text)

    def info(self):
        st = os.statvfs(self.root)
        host = os.statvfs(os.path.dirname(self.image))
        size = os.path.getsize(self.image)
        return {"image": self.image, "name": os.path.basename(self.image), "batocera": batocera_version(self.root),
                "free": st.f_bavail * st.f_frsize,
                "total": st.f_blocks * st.f_frsize, "free_h": hs(st.f_bavail * st.f_frsize),
                "total_h": hs(st.f_blocks * st.f_frsize), "image_size": size, "image_size_h": hs(size),
                "host_free": host.f_bavail * host.f_frsize, "host_free_h": hs(host.f_bavail * host.f_frsize)}

    def fs_geometry(self, dev):
        head = run(["dumpe2fs", "-h", dev], check=False).stdout
        bc = re.search(r"^Block count:\s*(\d+)", head, re.M)
        bs = re.search(r"^Block size:\s*(\d+)", head, re.M)
        if not (bc and bs):
            raise Fail("Couldn't read the image's SHARE filesystem (is it ext4?).")
        return int(bc.group(1)) * int(bs.group(1)), int(bs.group(1))

    def overhead(self, dev):
        """Share of each added or removed block group taken by its inode table and bitmaps."""
        head = run(["dumpe2fs", "-h", dev], check=False).stdout
        keys = ("Inodes per group", "Inode size", "Blocks per group", "Block size", "Block count", "Reserved block count")
        g = {k: re.search(r"^{}:\s*(\d+)".format(k), head, re.M) for k in keys}
        if not all(g.values()):
            return 0.0
        n = {k: int(v.group(1)) for k, v in g.items()}
        tables = (n["Inodes per group"] * n["Inode size"] + 2 * n["Block size"]) / float(n["Blocks per group"] * n["Block size"])
        reserved = n["Reserved block count"] / float(max(n["Block count"], 1))  # space kept back for root
        return min(tables + reserved, 0.5)

    def min_fs_bytes(self, dev, bs):
        m = re.search(r"(\d+)\s*$", run(["resize2fs", "-P", dev], check=False).stdout.strip())
        return int(m.group(1)) * bs if m else None

    def share_is_last(self):
        return not any(p["start"] * 512 > self.start for p in parse_dump(out(["sfdisk", "-d", self.image])))

    def op_resize_info(self):
        """What resizing can do: the free space now, and the least it can shrink to."""
        info = self.info()
        fs_bytes, bs = self.fs_geometry(self.dev)
        least = self.min_fs_bytes(self.dev, bs)
        # free space if shrunk as far as it goes (with a little headroom resize2fs needs)
        min_free = None if least is None else max(least * 102 // 100 - (fs_bytes - info["free"]), 0)
        info.update(fs_bytes=fs_bytes, min_free=min_free, min_free_h=hs(min_free or 0), last=self.share_is_last())
        return info

    def op_resize(self, rid, want_free):
        want_free = int(want_free)
        if want_free < 512 * MIB:
            raise Fail("Keep at least 0.5 GB free, or Batocera may not be able to start.")
        if not self.share_is_last():
            raise Fail("SHARE isn't the last partition in this image, so it can't be resized.")
        old = self.info()
        fs_bytes, bs = self.fs_geometry(self.dev)
        change = (want_free - old["free"]) / (1.0 - self.overhead(self.dev))  # groups bring their own inode tables
        target = -(-(fs_bytes + int(change)) // MIB) * MIB
        if abs(target - fs_bytes) < 32 * MIB:
            return {"unchanged": True, "info": old}
        grow = target > fs_bytes
        if grow and target - fs_bytes + 64 * MIB > old["host_free"]:
            raise Fail("Not enough space on the drive holding the image: growing needs {}, and {} is free there."
                       .format(hs(target - fs_bytes), old["host_free_h"]))
        old_dump = out(["sfdisk", "-d", self.image])
        old_size = os.path.getsize(self.image)
        limited = False
        self.stage(rid, "Closing the files inside the image...")
        os.sync()
        self.m.umount(self.root)
        try:
            self.detach()
            dev = self.attach()
            self.stage(rid, "Checking the image before resizing...")
            r = run(["e2fsck", "-f", "-p", dev], check=False)
            if r.returncode >= 4:
                raise Fail("The image has errors that must be fixed before it can be resized, so nothing was changed:\n"
                           + (r.stdout + r.stderr).strip()[-800:])
            if not grow:
                least = self.min_fs_bytes(dev, bs)
                if least and target < least * 102 // 100:
                    target = -(-(least * 102 // 100) // MIB) * MIB
                    limited = True
                if target >= fs_bytes:
                    raise Fail("The image can't get any smaller: the files in it fill all but {}.".format(old["free_h"]))
                self.stage(rid, "Shrinking the filesystem (this moves data inside the image and can take a while)...")
                r = run(["resize2fs", dev, "{}K".format(target // 1024)], check=False)
                if r.returncode != 0:
                    raise Fail("Shrinking failed, and the image was left at its old size:\n" + (r.stdout + r.stderr).strip()[-800:])
            self.detach()
            self.stage(rid, "Changing the image file's size..." if not grow else "Making the image file bigger...")
            new_size = self.start + target + MIB  # 1 MiB spare at the end: room for a GPT backup table
            lines = []
            for line in old_dump.splitlines():
                if line.startswith("last-lba"):
                    continue
                part = parse_dump(line)
                if part and part[0]["start"] * 512 == self.start:
                    line = re.sub(r"size=\s*\d+,\s*", "", line)  # SHARE fills the rest
                lines.append(line)
            cmd = ["sfdisk", "-q", "--no-reread", "--no-tell-kernel"]
            if "--wipe-partitions" in run(["sfdisk", "--help"], check=False).stdout:
                cmd += ["--wipe", "never", "--wipe-partitions", "never"]
            try:
                os.truncate(self.image, new_size)
                w = run(cmd + [self.image], check=False, input_text="\n".join(lines) + "\n")
                if w.returncode != 0:
                    raise Fail("Writing the partition table failed:\n" + w.stderr.strip())
            except (Fail, OSError) as e:
                os.truncate(self.image, old_size)
                run(cmd + [self.image], check=False, input_text=old_dump)
                raise Fail("Resizing failed and the old layout was put back: {}".format(e))
            dev = self.attach()
            self.stage(rid, "Fitting the filesystem to its new size...")
            r = run(["resize2fs", dev], check=False)
            if r.returncode != 0:
                raise Fail("The image file was resized, but the filesystem couldn't be fitted to it:\n"
                           + (r.stdout + r.stderr).strip()[-800:])
        finally:
            if not self.dev:
                self.attach()
            self.m.mount(self.dev, self.root, readonly=False)
        new = self.info()
        return {"grew": grow, "limited": limited, "old_h": hs(old_size), "new_h": new["image_size_h"], "info": new}

    def entry_path(self, rel):
        """The path of an entry itself (a link is returned as the link, never followed)."""
        rel = (rel or "").strip("/")
        if not rel:
            raise Fail("That would be the whole image.")
        parent = safe_join(self.root, posixpath.dirname(rel))
        name = posixpath.basename(rel)
        if name in ("", ".", ".."):
            raise Fail("Not a valid name.")
        full = os.path.join(parent, name)
        if not os.path.lexists(full):
            raise Fail("{} doesn't exist in the image.".format(rel))
        return full

    def op_list(self, path=""):
        base = safe_join(self.root, path)
        items = []
        for e in os.scandir(base):
            if not path and e.name == "lost+found":
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            is_dir = e.is_dir(follow_symlinks=False)
            item = {"name": e.name, "dir": is_dir, "link": e.is_symlink(), "mtime": int(st.st_mtime)}
            if is_dir:
                try:
                    item["count"] = len(os.listdir(e.path))
                except OSError:
                    item["count"] = None
            else:
                item["size"], item["size_h"] = st.st_size, hs(st.st_size)
            items.append(item)
        items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        return {"path": (path or "").strip("/"), "items": items, "info": self.info()}

    def op_delete(self, paths):
        done = 0
        for rel in paths:
            full = self.entry_path(rel)
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            else:
                os.remove(full)
            done += 1
        os.sync()
        return {"deleted": done, "info": self.info()}

    def op_mkdir(self, path, name):
        if not name or "/" in name or name in (".", ".."):
            raise Fail("Not a valid folder name.")
        full = os.path.join(safe_join(self.root, path), name)
        if os.path.lexists(full):
            raise Fail("{} already exists.".format(name))
        os.mkdir(full, 0o755)
        return {"info": self.info()}

    def copy(self, rid, args, total, nfiles=None):
        cmd = ["rsync"] + rsync_live_args() + ["-rlt", "--info=progress2", "--no-inc-recursive"] + args
        meter = RateMeter()
        counter = FileCounter()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     env=dict(os.environ, LC_ALL="C"), start_new_session=True)
        buf = b""
        while True:
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                break
            buf += chunk
            pieces = re.split(rb"[\r\n]", buf)
            buf = pieces.pop()
            for piece in pieces:
                if counter.feed(piece):
                    continue
                m = re.match(rb"^\s*([\d,]+)\s+\d+%", piece)
                if not m:
                    continue
                done = int(m.group(1).replace(b",", b""))
                rate = meter.add(done)
                if time.time() - self.last > 0.2:
                    self.last = time.time()
                    files = [min(counter.done, nfiles), nfiles] if nfiles is not None else None
                    self.emit(t="progress", id=rid, done=done, total=total, rate=rate, files=files)
        err = self.proc.stderr.read().decode("utf-8", "replace")
        rc = self.proc.wait()
        self.proc = None
        if self.cancelled.is_set():
            self.cancelled.clear()
            raise Fail("Stopped. Anything copied before you stopped was kept.")
        if rc != 0:
            raise Fail("Copying failed (rsync code {}):\n{}".format(rc, "\n".join(err.strip().splitlines()[-10:])))

    def op_add(self, rid, srcs, dest):
        dest_dir = safe_join(self.root, dest)
        if not os.path.isdir(dest_dir):
            raise Fail("The folder to add to doesn't exist.")
        total = 0
        for src_ in srcs:
            if not os.path.exists(src_):
                raise Fail("Not found: " + src_)
            total += tree_size(src_)[0]
        free = os.statvfs(self.root)
        free = free.f_bavail * free.f_frsize
        if total + 16 * MIB > free:
            raise Fail("Not enough free space in the image: that needs {}, and {} is free.".format(hs(total), hs(free)))
        self.copy(rid, [x.rstrip("/") for x in srcs] + [dest_dir + "/"], total, sum(count_files(x) for x in srcs))
        os.sync()
        return {"added": len(srcs), "bytes": total, "info": self.info()}

    def op_extract(self, rid, paths, dest):
        dest = os.path.realpath(dest or "")
        if not os.path.isdir(dest):
            dest = make_user_dir(dest, self.uid, self.gids, self.user_gid())  # created, unless its drive is missing
        fulls = [self.entry_path(p) for p in paths]
        total = sum(tree_size(f)[0] for f in fulls)
        self.copy(rid, fulls + [dest + "/"], total, sum(count_files(f) for f in fulls))
        for f in fulls:  # what was copied out belongs to the user
            top = os.path.join(dest, os.path.basename(f))
            for dirpath, dirnames, filenames in os.walk(top):
                for n in [dirpath] + [os.path.join(dirpath, x) for x in dirnames + filenames]:
                    try:
                        os.lchown(n, self.uid, -1 if not self.gids else sorted(self.gids)[0])
                    except OSError:
                        pass
            if os.path.lexists(top) and not os.path.isdir(top):
                try:
                    os.lchown(top, self.uid, -1)
                except OSError:
                    pass
        return {"copied": len(fulls), "bytes": total, "dest": dest}

    def op_search(self, q, limit=300):
        """Files and folders anywhere in the image whose name contains q."""
        q = (q or "").strip().casefold()
        if len(q) < 2:
            raise Fail("Type at least 2 letters to search.")
        items, more = [], False
        for dirpath, dirnames, filenames in os.walk(self.root):
            rel_dir = os.path.relpath(dirpath, self.root)
            rel_dir = "" if rel_dir == "." else rel_dir
            if not rel_dir and "lost+found" in dirnames:
                dirnames.remove("lost+found")
            dirnames.sort()
            for name in dirnames + sorted(filenames):
                if q not in name.casefold():
                    continue
                if len(items) >= limit:
                    more = True
                    break
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                is_dir = _stat.S_ISDIR(st.st_mode)
                it = {"name": name, "path": os.path.join(rel_dir, name) if rel_dir else name, "dir": is_dir,
                      "link": _stat.S_ISLNK(st.st_mode), "mtime": int(st.st_mtime)}
                if not is_dir:
                    it["size"], it["size_h"] = st.st_size, hs(st.st_size)
                items.append(it)
            if more:
                break
        return {"items": items, "more": more}

    def user_gid(self):
        return sorted(self.gids)[0] if self.gids else 0

    def zip_saves(self, rid, src, zpath, arcroot, label):
        meter = RateMeter()

        def progress(done, total, n, nt):
            if time.time() - self.last > 0.2 or done >= total:
                self.last = time.time()
                self.emit(t="progress", id=rid, done=done, total=total, rate=meter.add(done), files=[n, nt])
        self.stage(rid, label)
        try:
            return zip_folder(src, zpath, arcroot, progress, self.cancelled)
        except Cancelled:
            self.cancelled.clear()
            raise Fail("Stopped. Nothing was changed.")

    def op_backup(self, rid, dest):
        """Zip the image's saves folder onto the user's computer."""
        saves = os.path.join(self.root, "saves")
        if not os.path.isdir(saves):
            raise Fail("This image has no saves folder.")
        folder = make_user_dir(dest, self.uid, self.gids, self.user_gid())
        size = tree_size(saves)[0]
        if shutil.disk_usage(folder).free < size * 105 // 100 + 64 * MIB:
            raise Fail("Not enough space in {} for a backup of {} of saves.".format(folder, hs(size)))
        stem = os.path.splitext(os.path.basename(self.image))[0]
        zpath = unique_path(os.path.join(folder, "{} saves {}.zip".format(stem, time.strftime("%Y-%m-%d %H%M%S"))))
        n, total, links = self.zip_saves(rid, saves, zpath, "saves", "Backing up the image's saves...")
        chown_tree(zpath, self.uid, self.user_gid())
        return {"path": zpath, "folder": folder, "files": n, "bytes": total, "size_h": hs(os.path.getsize(zpath)), "links": links}

    def drive_share(self, spec):
        """The Batocera drive's SHARE, writable: (root, True if it was mounted here)."""
        def mount_info(args):
            try:
                fs = json.loads(run(["findmnt", "-J", "-o", "TARGET,OPTIONS"] + args, check=False).stdout or "{}")
                return (fs.get("filesystems") or [None])[0]
            except ValueError:
                return None
        if spec.get("path"):
            root = os.path.realpath(spec["path"])
            if not os.path.isdir(root):
                raise Fail("Folder not found: " + root)
            if root == self.root or root.startswith(self.root + "/") or self.root.startswith(root + "/"):
                raise Fail("That's the image itself. Choose your Batocera drive's SHARE.")
            if not any(os.path.isdir(os.path.join(root, x)) for x in ("saves", "roms")):
                raise Fail("{} doesn't look like a Batocera SHARE (it has no saves or roms folder).".format(root))
            m = mount_info(["-T", root])
            if m and "ro" in (m.get("options") or "").split(","):
                raise Fail("{} is mounted read-only, so saves can't be copied to it.".format(m.get("target")))
            return root, False
        dev = spec.get("dev") or ""
        if not dev.startswith("/dev/") or not os.path.exists(dev):
            raise Fail("That drive isn't connected any more.")
        if dev == self.dev:
            raise Fail("That's the image itself. Choose your Batocera drive.")
        if run(["blkid", "-p", "-o", "value", "-s", "LABEL", dev], check=False).stdout.strip() != "SHARE":
            raise Fail("{} isn't a SHARE partition.".format(dev))
        m = mount_info(["--source", dev])
        if m:
            if "ro" in (m.get("options") or "").split(","):
                raise Fail("The drive's SHARE is mounted read-only at {}. Eject the drive in your file manager "
                           "(or unplug it and plug it back in), then try again.".format(m.get("target")))
            return m["target"], False
        root = self.m.tempdir()
        self.m.mount(dev, root, readonly=False)
        return root, True

    def release_drive(self, root, mounted):
        os.sync()
        if mounted:
            try:
                self.m.umount(root)
            except Fail:
                run(["umount", "-l", root], check=False)

    def sync_dry(self, src, dst, limit=300):
        """What a newer-wins copy from src to dst would do: new files, and files it would replace."""
        res = {"new": 0, "replace": [], "replace_count": 0, "bytes": 0, "files": 0}
        if not os.path.isdir(src):
            return res
        r = run(["rsync", "-rltu", "-n", "--modify-window=1", "--out-format=%i\t%l\t%n", src + "/", dst + "/"], check=False)
        if r.returncode != 0:
            raise Fail("Comparing the saves failed:\n" + r.stderr.strip()[-600:])
        for line in r.stdout.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3 or not parts[0].startswith(">f"):
                continue
            size = int(parts[1]) if parts[1].isdigit() else 0
            res["bytes"] += size
            res["files"] += 1
            if parts[0][2:3] == "+":
                res["new"] += 1
                continue
            res["replace_count"] += 1
            if len(res["replace"]) < limit:
                try:
                    a, b = os.lstat(os.path.join(src, parts[2])), os.lstat(os.path.join(dst, parts[2]))
                    res["replace"].append({"path": parts[2], "new_mtime": int(a.st_mtime), "old_mtime": int(b.st_mtime),
                                           "new_size": a.st_size, "old_size": b.st_size})
                except OSError:
                    res["replace"].append({"path": parts[2]})
        res["bytes_h"] = hs(res["bytes"])
        return res

    def op_sync_preview(self, spec):
        root, mounted = self.drive_share(spec)
        try:
            img, drv = os.path.join(self.root, "saves"), os.path.join(root, "saves")
            return {"drive_root": root if not mounted else "", "to_drive": self.sync_dry(img, drv),
                    "to_image": self.sync_dry(drv, img), "image_saves_h": hs(tree_size(img)[0]) if os.path.isdir(img) else "none",
                    "drive_saves_h": hs(tree_size(drv)[0]) if os.path.isdir(drv) else "none"}
        finally:
            self.release_drive(root, mounted)

    def op_sync(self, rid, spec, direction, backup, dest):
        """Copy newer saves across. Nothing is ever deleted, and every file the sync would overwrite
        is moved into the sync's folder on the user's computer first. With backup, both saves
        folders are zipped (and read back) before anything changes."""
        if direction not in ("both", "to_drive", "to_image"):
            raise Fail("Choose which way to sync.")
        root, mounted = self.drive_share(spec)
        folder = None
        try:
            img, drv = os.path.join(self.root, "saves"), os.path.join(root, "saves")
            base = make_user_dir(dest, self.uid, self.gids, self.user_gid())
            folder = unique_path(os.path.join(base, "Saves sync " + time.strftime("%Y-%m-%d %H%M%S")))
            os.mkdir(folder)
            os.lchown(folder, self.uid, self.user_gid())
            passes = []
            if direction in ("both", "to_drive"):
                passes.append(("to_drive", img, drv, "replaced on the drive", "Copying newer saves to the drive..."))
            if direction in ("both", "to_image"):
                passes.append(("to_image", drv, img, "replaced in the image", "Copying newer saves into the image..."))
            plan = {k: self.sync_dry(a, b) for k, a, b, _, _ in passes}
            # room for what's copied, checked before anything changes
            if "to_drive" in plan and plan["to_drive"]["bytes"] + 16 * MIB > shutil.disk_usage(root).free:
                raise Fail("Not enough free space on the drive for the saves to copy ({}). Nothing was changed.".format(plan["to_drive"]["bytes_h"]))
            if "to_image" in plan and plan["to_image"]["bytes"] + 16 * MIB > shutil.disk_usage(self.root).free:
                raise Fail("Not enough free space in the image for the saves to copy ({}). Grow the image first. Nothing was changed.".format(plan["to_image"]["bytes_h"]))
            replaced_bytes = sum(sum(x.get("old_size", 0) for x in plan[k]["replace"]) for k in plan)
            need = replaced_bytes + 64 * MIB
            if backup:
                need += sum(tree_size(d)[0] for d in (img, drv) if os.path.isdir(d))
            if shutil.disk_usage(folder).free < need:
                raise Fail("Not enough space in {} to keep the backup ({} needed). Nothing was changed.".format(base, hs(need)))
            backups = []
            if backup:
                for d, name, label in ((img, "image saves.zip", "Backing up the image's saves..."),
                                       (drv, "drive saves.zip", "Backing up the drive's saves...")):
                    if os.path.isdir(d):
                        z = os.path.join(folder, name)
                        self.zip_saves(rid, d, z, "saves", label)
                        backups.append(z)
            done = {}
            try:
                for k, src_, dst_, keep, label in passes:
                    if not plan[k]["files"]:
                        done[k] = 0
                        continue
                    self.stage(rid, label)
                    self.copy(rid, ["-u", "--modify-window=1", "--backup", "--backup-dir=" + os.path.join(folder, keep),
                                    src_ + "/", dst_ + "/"], plan[k]["bytes"], plan[k]["files"])
                    done[k] = plan[k]["files"]
            except Fail as e:
                raise Fail("{} Any save that was replaced is kept in {}.".format(e, folder))
            os.sync()
            return {"to_drive": done.get("to_drive", 0), "to_image": done.get("to_image", 0),
                    "replaced": sum(plan[k]["replace_count"] for k in done), "folder": folder,
                    "backups": backups, "info": self.info()}
        finally:
            if folder and os.path.isdir(folder):
                chown_tree(folder, self.uid, self.user_gid())
                try:
                    os.rmdir(folder)  # only if empty: no backup asked for and nothing replaced
                except OSError:
                    pass
            self.release_drive(root, mounted)

    def close(self):
        result = {"fsck": None}
        if self.root:
            os.sync()
            try:
                self.m.umount(self.root)
            except Fail:
                run(["umount", "-l", self.root], check=False)
            r = run(["e2fsck", "-f", "-n", self.dev], check=False)
            result["fsck"] = r.returncode == 0
            result["fsck_text"] = "" if r.returncode == 0 else r.stdout.strip()[-1200:]
            self.root = None
        self.m.cleanup()
        return result


def editor_main():
    import queue
    lock = threading.Lock()

    def emit(**kw):
        with lock:
            sys.stdout.write(json.dumps(kw) + "\n")
            sys.stdout.flush()

    try:
        req = json.loads(sys.stdin.readline() or "{}")
    except ValueError:
        emit(t="error", text="No request received.")
        return 2
    ed = Editor(req, emit)
    q = queue.Queue()

    def reader():
        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("op") == "cancel":
                ed.cancelled.set()
                if ed.proc:
                    stop_group(ed.proc)
                continue
            q.put(msg)
        q.put(None)  # the window went away: close the image
    try:
        emit(t="ready", info=ed.open())
    except Exception as e:
        ed.close()
        emit(t="error", text=str(e) if isinstance(e, Fail) else "Unexpected error: {!r}".format(e))
        return 1
    threading.Thread(target=reader, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *a: q.put(None))
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the terminal's Ctrl+C: the front end sends "cancel" instead
    while True:
        msg = q.get()
        if msg is None or msg.get("op") == "close":
            res = ed.close()
            emit(t="reply", id=(msg or {}).get("id"), ok=True, result=res)
            emit(t="closed")
            return 0
        rid, op = msg.get("id"), msg.get("op")
        try:
            if op == "list":
                res = ed.op_list(msg.get("path", ""))
            elif op == "info":
                res = ed.info()
            elif op == "delete":
                res = ed.op_delete(msg.get("paths") or [])
            elif op == "mkdir":
                res = ed.op_mkdir(msg.get("path", ""), msg.get("name", ""))
            elif op == "add":
                res = ed.op_add(rid, msg.get("srcs") or [], msg.get("dest", ""))
            elif op == "extract":
                res = ed.op_extract(rid, msg.get("paths") or [], msg.get("dest", ""))
            elif op == "resize_info":
                res = ed.op_resize_info()
            elif op == "resize":
                res = ed.op_resize(rid, msg.get("free", 0))
            elif op == "search":
                res = ed.op_search(msg.get("q", ""))
            elif op == "backup":
                res = ed.op_backup(rid, msg.get("dest", ""))
            elif op == "sync_preview":
                res = ed.op_sync_preview(msg.get("drive") or {})
            elif op == "sync":
                res = ed.op_sync(rid, msg.get("drive") or {}, msg.get("direction"), bool(msg.get("backup")), msg.get("dest", ""))
            else:
                raise Fail("Unknown request.")
            emit(t="reply", id=rid, ok=True, result=res)
        except Fail as e:
            emit(t="reply", id=rid, ok=False, error=str(e))
        except OSError as e:
            emit(t="reply", id=rid, ok=False, error="{}: {}".format(e.strerror or "Error", e.filename or ""))
        except Exception as e:
            emit(t="reply", id=rid, ok=False, error="Unexpected error: {!r}".format(e))


class EditorRun:
    """The page's side of an editing session: one password prompt, then requests and replies."""

    def __init__(self, image, gui):
        user = real_user()
        self.image, self.gui = os.path.realpath(image), gui
        cmd = elevate_prefix(gui) + [sys.executable, SCRIPT, "--editor"]
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                                     universal_newlines=True, bufsize=1)
        self.lock = threading.Lock()
        self.replies, self.waiting = {}, {}
        self.progress = self.stage = self.rate = self.files = None
        self.ready = threading.Event()
        self.ready_info = self.error = None
        self.closed = False
        self.next_id = 0
        self.send({"image": image, "uid": user.pw_uid, "gid": user.pw_gid})
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()

    def reopen(self):
        """Close the image and open it again in a new editor (asks for the password again)."""
        old = self.proc
        try:
            self.close()
        except Fail:
            pass
        try:
            old.wait(120)
        except subprocess.TimeoutExpired:
            old.kill()
        self.__init__(self.image, self.gui)
        return self.wait_ready()

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def read(self, proc):
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("t")
            if t == "ready":
                self.ready_info = ev["info"]
                self.ready.set()
            elif t == "error":
                self.error = ev.get("text")
                self.ready.set()
            elif t == "progress":
                self.progress = [ev["done"], ev["total"]]
                self.rate, self.files = ev.get("rate"), ev.get("files")
            elif t == "stage":
                self.stage = ev.get("text")
            elif t == "reply":
                with self.lock:
                    self.replies[ev.get("id")] = ev
                    w = self.waiting.pop(ev.get("id"), None)
                if w:
                    w.set()
            elif t == "closed":
                self.closed = True
        rc = proc.wait()
        if proc is not self.proc:  # an editor that was replaced by reopen()
            return
        self.closed = True
        if not self.ready.is_set():
            self.error = ("The password request was cancelled or refused, so the image wasn't opened."
                          if rc in (1, 126, 127) else "The editor stopped unexpectedly (code {}).".format(rc))
            self.ready.set()
        with self.lock:
            for w in self.waiting.values():
                w.set()

    def wait_ready(self, timeout=None):
        self.ready.wait(timeout)
        if self.error:
            raise Fail(self.error)
        return self.ready_info

    def call(self, op, **kw):
        if self.closed:
            raise Fail("The image is closed.")
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            ev = self.waiting[rid] = threading.Event()
        self.progress = self.stage = self.rate = self.files = None
        self.send(dict(kw, op=op, id=rid))
        ev.wait()
        with self.lock:
            rep = self.replies.pop(rid, None)
        if rep is None:
            raise Fail("The editor stopped unexpectedly.")
        if not rep.get("ok"):
            raise Fail(rep.get("error") or "That didn't work.")
        return rep.get("result")

    def cancel(self):
        try:
            self.send({"op": "cancel"})
        except (OSError, ValueError):
            pass

    def close(self):
        if self.closed:
            return {"fsck": None}
        try:
            return self.call("close")
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

# ======================================================================
# Terminal interface
# ======================================================================
COLOUR = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
UTF8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
SYM = {"ok": "✔", "bad": "✖", "warn": "⚠", "arrow": "➜", "dot": "•", "full": "█", "empty": "░",
       "line": "─", "star": "★"} if UTF8 else \
    {"ok": "OK", "bad": "X", "warn": "!", "arrow": ">", "dot": "-", "full": "#", "empty": ".", "line": "-", "star": "*"}
try:
    import readline
    readline.set_completer_delims(" \t\n")
    readline.parse_and_bind("tab: complete")
except ImportError:
    readline = None


def paint(code, text, prompt=False):
    if not COLOUR:
        return str(text)
    if prompt and readline:
        return "\001\033[{}m\002{}\001\033[0m\002".format(code, text)
    return "\033[{}m{}\033[0m".format(code, text)


def bold(t): return paint("1", t)
def dim(t): return paint("2", t)
def red(t): return paint("1;31", t)
def green(t): return paint("32", t)
def yellow(t): return paint("33", t)
def cyan(t): return paint("1;36", t)
def blue(t): return paint("1;34", t)
def magenta(t): return paint("1;35", t)


def ok(msg): print("  {} {}".format(green(SYM["ok"]), msg))
def bad(msg): print("  {} {}".format(red(SYM["bad"]), msg))
def warn(msg): print("  {} {}".format(yellow(SYM["warn"]), yellow(msg)))
def info(msg=""): print("  " + msg if msg else "")
def hint(msg): print("  " + dim(msg))


def width():
    return min(74, shutil.get_terminal_size((80, 20)).columns - 2)


TUI_STEPS = 7


def step(n, title, of=None):
    print()
    print(cyan("Step {} of {}  {}".format(n, of or TUI_STEPS, title)))
    print(cyan(SYM["line"] * width()))


class IdleTimeout(Exception):
    pass


class IdleStopped(Exception):
    """The password wasn't given again after inactivity (not a Fail, so no retry loop can swallow it)."""


# Closing administrator access in the terminal after IDLE_LOCK seconds at a question: "on" while a password
# has been used (running as root through sudo/doas, or an image open); "lock" and "unlock" are hooks
# (the editor closes the image and opens it again).
TUI_IDLE = {"on": False, "lock": None, "unlock": None}


def _idle_alarm(signum, frame):
    raise IdleTimeout()


def tui_password_again():
    """Check the person's password again with sudo or doas, as the person (not root). True if it was right."""
    euid = os.geteuid()
    user = real_user()
    if euid == 0:
        tool = "sudo" if os.environ.get("SUDO_USER") else ("doas" if os.environ.get("DOAS_USER") else None)
    else:
        tool = next((t for t in ("sudo", "doas") if shutil.which(t)), None)
    if not tool or not shutil.which(tool) or user.pw_uid == 0:
        return True  # no password was used to start with
    env, pre = None, None
    if euid == 0:
        env = dict(os.environ, HOME=user.pw_dir, USER=user.pw_name, LOGNAME=user.pw_name)

        def pre():
            os.initgroups(user.pw_name, user.pw_gid)
            os.setgid(user.pw_gid)
            os.setuid(user.pw_uid)
    if tool == "sudo":
        cmds = [["sudo", "-k", "-v", "-p", "  Password for %p: "]]
    else:
        cmds = [["doas", "-L"], ["doas", "true"]]
    try:
        for c in cmds:
            if subprocess.call(c, env=env, preexec_fn=pre) != 0 and c[-1] != "-L":
                return False
    except OSError:
        return False
    return True


def tui_idle_unlock():
    print()
    print()
    warn(bold("🔒 Closed after {} minutes without activity".format(IDLE_MINUTES)))
    for line in textwrap.wrap(IDLE_TEXT, max(40, width() - 6)):
        hint("  " + line)
    if TUI_IDLE["lock"]:
        TUI_IDLE["lock"]()
    print()
    info(bold("Your password is needed again") + dim("  (only because of the {} minutes without activity)".format(IDLE_MINUTES)))
    sys.stdout.flush()
    if not tui_password_again():
        raise IdleStopped("The password wasn't entered again, so this was stopped for your security. Nothing else was changed.")
    if TUI_IDLE["unlock"]:
        TUI_IDLE["unlock"]()
    ok("Thanks, carrying on where you left off. The last question is asked again below.")


def ask(prompt, default=None, completions=None):
    if readline:
        readline.set_completer(completions)
    extra = " [{}]".format(default) if default not in (None, "") else ""
    text = "  {} {}{}: ".format(paint("1;35", SYM["arrow"], True), paint("1", prompt, True), paint("2", extra, True))
    guard = TUI_IDLE["on"] and hasattr(signal, "SIGALRM")
    old = signal.signal(signal.SIGALRM, _idle_alarm) if guard else None
    try:
        if guard:
            signal.alarm(IDLE_LOCK)
        answer = input(text).strip()
        if guard:
            signal.alarm(0)
    except IdleTimeout:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
        tui_idle_unlock()
        return ask(prompt, default, completions)
    except EOFError:
        print()
        raise Fail("No input received, stopping.")
    finally:
        if guard:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
    return answer if answer else ("" if default is None else str(default))


def yes(prompt, default=True):
    while True:
        a = ask(prompt + (" (Y/n)" if default else " (y/N)")).lower()
        if not a:
            return default
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        hint("Please answer y or n.")


def choose(prompt, options, default=1):
    """Numbered menu. options: list of (label, description). Returns index."""
    for i, (label, desc) in enumerate(options, 1):
        info("{}  {}{}".format(bold(str(i) + "."), label, dim("  " + desc) if desc else ""))
    while True:
        a = ask(prompt, default)
        if a.isdigit() and 1 <= int(a) <= len(options):
            return int(a) - 1
        hint("Enter a number from 1 to {}.".format(len(options)))


def word_completer(words):
    def complete(text, state):
        hits = [w for w in words if w.lower().startswith(text.lower())]
        return hits[state] if state < len(hits) else None
    return complete


def path_completer(text, state):
    hits = [p + "/" if os.path.isdir(p) else p for p in glob.glob(os.path.expanduser(text) + "*")]
    return hits[state] if state < len(hits) else None


class Bar:
    def __init__(self):
        self.start = time.time()
        self.last = 0.0
        self.tty = sys.stdout.isatty()
        self.shown = False

    def update(self, done, total, force=False, pct=False, rate=None, files=None):
        now = time.time()
        if not self.tty or (not force and now - self.last < 0.25):
            return
        self.last = now
        total = max(int(total), 1)
        done = min(done, total)
        frac = done / total
        w = max(10, min(32, shutil.get_terminal_size((80, 20)).columns - (80 if files else 52)))
        filled = int(frac * w)
        if rate is None:
            rate = done / max(now - self.start, 0.001)
        eta = int((total - done) / rate) if rate > 0 and done else 0
        line = "  {}{} {:5.1f}%  {} of {}  {}/s{}  {}".format(
            green(SYM["full"] * filled), dim(SYM["empty"] * (w - filled)), frac * 100,
            hs(done), hs(total), hs(rate), "  {:,} of {:,} files".format(files[0], files[1]) if files else "",
            "{}:{:02d} left".format(eta // 60, eta % 60) if eta else "")
        if pct:
            line = "  {}{} {:5.1f}%".format(green(SYM["full"] * filled), dim(SYM["empty"] * (w - filled)), frac * 100)
        sys.stdout.write("\r\033[K" + line)
        sys.stdout.flush()
        self.shown = True

    def end(self):
        if self.shown and self.tty:
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()
        self.shown = False
        self.start = time.time()


def welcome_tui():
    w = width()
    print()
    print(cyan(SYM["line"] * w))
    print(cyan("  {}".format(APP)) + dim("  v" + VERSION))
    print(cyan(SYM["line"] * w))
    for line in (
        "This turns your Batocera USB drive into a single bootable " + bold(".img") + " file.",
        "Copy that file onto a " + bold("Ventoy") + " multiboot drive and Batocera appears in",
        "Ventoy's menu next to your other systems. Your saves, settings and",
        "favourites live inside the image, so they're kept between boots.",
        "",
        "You choose which game systems to include, so the image only needs",
        "to be as big as your games plus room for new saves.",
        "",
        green(SYM["ok"]) + " Your Batocera drive is only read, never changed.",
        green(SYM["ok"]) + " You can stop at any time with Ctrl+C.",
    ):
        info(line)


def tui_check():
    ok("{} with Python {}".format(distro_name(), sys.version.split()[0]))
    missing = missing_tools()
    if not missing:
        ok("All the tools it needs are installed")
        return
    for t in missing:
        bad("Missing: " + bold(t))
    cmds, note = install_plan(missing)
    if cmds is None:
        raise Fail(note)
    info()
    info("They can be installed with:")
    for c in cmds:
        info("  " + bold(" ".join(c)))
    if note:
        hint(note)
    if not yes("Install them now? (asks for your password)"):
        raise Fail("Missing tools: " + ", ".join(missing))
    if not run_install(cmds, gui=False):
        raise Fail("Installing failed. Install them yourself, then start this again.")
    still = missing_tools()
    if still:
        raise Fail("Still missing after installing: " + ", ".join(still))
    ok("Everything installed")


def tui_source(args, mounts):
    if args.from_image:
        src = source_from_image(args.from_image, mounts)
        ok("Using image file " + bold(src.boot_path))
        return src
    while True:
        drives = detect_drives()
        if args.disk:
            drives = [d for d in drives if d["disk"] == args.disk]
        if drives:
            for i, d in enumerate(drives, 1):
                info("{}  {}  {}  {}  {}".format(bold(str(i) + "."), bold(d["disk"]), hs(d["size"]),
                                                 d["model"], dim(d["tran"])))
                hint("    BATOCERA: {}   SHARE: {}{}".format(d["boot"], d["share"],
                                                            "  (mounted at {})".format(d["share_mount"]) if d["share_mount"] else ""))
            if len(drives) == 1:
                if yes("Use this drive?"):
                    pick = drives[0]
                else:
                    pick = None
            else:
                a = ask("Which drive? Enter its number, or 0 for none of these", 1)
                pick = drives[int(a) - 1] if a.isdigit() and 1 <= int(a) <= len(drives) else None
            if pick:
                src = source_from_drive(pick)
                ensure_share_dir(src, mounts)
                ok("Using " + bold(src.label))
                return src
        else:
            warn("No Batocera drive found.")
            hint("Looking for a drive with partitions labelled BATOCERA and SHARE.")
        print()
        c = choose("What now?", [("Scan again", "after plugging the drive in"),
                                 ("Choose BATOCERA and SHARE myself", "if they're elsewhere or renamed"),
                                 ("Exit", "")])
        if c == 2:
            raise Fail("Stopped. Nothing was changed.")
        if c == 1:
            for p in mounted_partitions():
                hint("  {:<14} {:<10} {:<6} {}".format(p["node"], p["label"] or "-", p["fstype"], p["mount"]))
            boot = ask("Where is BATOCERA mounted? (folder)", completions=path_completer)
            share = ask("Where is SHARE? (folder containing roms)", completions=path_completer)
            try:
                src = source_from_paths(boot, share)
                ok("Using " + bold(src.label))
                return src
            except Fail as e:
                bad(str(e))


def show_systems(scan, included):
    rows = [s for s in systems_summary(scan) if s["games"]]
    if not rows:
        warn("None of the ROM folders contain games.")
        return []
    names = [r["name"] for r in rows]
    w = max(len(n) for n in names) + 2
    cols = max(1, min(4, (shutil.get_terminal_size((80, 20)).columns - 2) // (w + 11)))
    per = (len(rows) + cols - 1) // cols
    for r in range(per):
        line = ""
        for c in range(cols):
            i = c * per + r
            if i < len(rows):
                n = rows[i]["name"]
                cell = n.ljust(w) + rows[i]["size"].rjust(9) + "  "
                line += green(cell) if n in included else (bold(n.ljust(w)) + dim(rows[i]["size"].rjust(9)) + "  ")
        info(line)
    empty = len(scan["roms"]) - len(rows)
    if empty:
        hint("{} folder{} without games {} listed. {} still created, empty.".format(
            empty, "" if empty == 1 else "s", "isn't" if empty == 1 else "aren't", "It's" if empty == 1 else "They're"))
    return names


def pick_names(scan, names, verb):
    """Add folder names one at a time. Returns the list."""
    picked = []
    lookup = {n.lower(): n for n in names}
    hint("Type a folder name and press Enter (Tab completes). 'list' shows them, 'remove NAME' takes one out.")
    hint("Press Enter on an empty line when you're done.")
    while True:
        print()
        a = ask("Folder to {}, or Enter when done".format(verb), completions=word_completer(names))
        low = a.lower().rstrip("/")
        if not a:
            return picked
        if low == "list":
            show_systems(scan, picked if verb == "include" else [n for n in names if n not in picked])
            continue
        if low.startswith("remove "):
            n = lookup.get(low[7:].strip())
            if n in picked:
                picked.remove(n)
                ok("Removed " + n)
            else:
                bad("That folder isn't in your list.")
            continue
        n = lookup.get(low)
        if not n:
            bad("There's no ROM folder with games called '{}'. Type 'list' to see them.".format(a))
            continue
        if n in picked:
            hint(n + " is already in your list.")
            continue
        picked.append(n)
        extra = " + {} of bezels".format(hs(sum(e["bytes"] for _, _, e in extras_for(scan, [n])))) \
            if extras_for(scan, [n]) else ""
        ok("{} {} ({}{}). So far: {}".format("Added" if verb == "include" else "Excluding",
                                             bold(n), hs(scan["roms"][n]["bytes"]), extra, ", ".join(picked)))


def tui_systems(scan):
    info("Choose which game systems to include. Everything outside the roms folder")
    info("(saves, BIOS files, settings) is always copied, except bezels kept per system, which")
    info("only go with included systems. " + bezel_summary(scan))
    hint("An included system's whole folder is copied. If its gamelist.xml points to artwork, videos")
    hint("or manuals kept outside that folder, just those files come along too.")
    info()
    info(blue("Only want a few games from a system?") + " Leave it out here. The next step lets you")
    info("add just your favourites, collection games and games with saves from left-out systems.")
    info()
    names = show_systems(scan, [])
    if not names:
        return []
    info()
    while True:
        c = choose("How do you want to choose?", [
            ("Include everything", "all {} systems with games".format(len(names))),
            ("Include everything except…", "pick the systems to leave out"),
            ("Only include…", "pick the systems to keep"),
        ])
        if c == 0:
            selected = list(names)
        elif c == 1:
            left = pick_names(scan, names, "leave out")
            selected = [n for n in names if n not in left]
        else:
            selected = pick_names(scan, names, "include")
        total = sum(scan["roms"][n]["bytes"] for n in selected) + sum(e["bytes"] for _, _, e in extras_for(scan, selected))
        print()
        info("Including {} of {} systems, {}.".format(len(selected), len(names), bold(hs(total))))
        if selected and len(selected) <= 12:
            hint(", ".join(selected))
        if not selected:
            warn("No systems selected. Only favourites or games with saves (next step) would be included.")
        if yes("Continue with this?"):
            return selected


def tui_tags(g):
    tags = []
    if g["fav"]:
        tags.append(yellow(SYM["star"] + " favourite"))
    if g["system"].lower() in ARCADE:
        tags.append(yellow(SYM["warn"] + " arcade"))
    for c in g["cols"]:
        tags.append(dim("[" + c + "]"))
    if g["saves"]:
        tags.append(blue("{} save state{}".format(g["saves"], "" if g["saves"] == 1 else "s")))
    elif g["srm"]:
        tags.append(dim("in-game save only"))
    return " ".join(tags)


def tui_show_group(games, chosen, numbered=False, locked=None):
    locked = locked or {}
    current = None
    for i, g in enumerate(games, 1):
        if g["system"] != current:
            current = g["system"]
            n = sum(1 for x in games if x["system"] == current)
            k = sum(1 for x in games if x["system"] == current and (x["key"] in chosen or x["key"] in locked))
            info(bold(current) + dim("  {} of {} ticked".format(k, n)))
        why = locked.get(g["key"])
        mark = green("[x]") if why or g["key"] in chosen else dim("[ ]")
        num = "{:>3}. ".format(i) if numbered else "   "
        info(" {}{} {}  {}  {}{}".format(num, mark, g["name"], tui_tags(g), dim(g["size"]),
                                       dim("  (" + why + ")") if why else ""))


def parse_numbers(text, top):
    picked = set()
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        m = re.match(r"^(\d+)(?:-(\d+))?$", part)
        if not m:
            raise ValueError(part)
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if not (1 <= a <= b <= top):
            raise ValueError(part)
        picked.update(range(a, b + 1))
    return picked


def tui_group(title, games, chosen, note="", locked=None):
    """One section: select all, none, or pick games individually. Updates chosen.
    Games in locked are already included from the Systems step: shown ticked, can't be changed here."""
    locked = locked or {}
    free = [g for g in games if g["key"] not in locked]
    print()
    info(bold(title))
    if note:
        hint(note)
    while True:
        k = sum(1 for g in games if g["key"] in chosen or g["key"] in locked)
        added = [g for g in free if g["key"] in chosen]
        systems = sorted(set(g["system"] for g in games), key=str.lower)
        nl = len(games) - len(free)
        info("{} of {} game{} ticked{}, adding {} with artwork ({})".format(
            bold(k), len(games), "" if len(games) == 1 else "s",
            " ({} already included from the Systems step)".format(nl) if nl else "",
            bold(hs(sum(g["bytes"] for g in added))),
            ", ".join("{} {}".format(s_, sum(1 for g in games if g["system"] == s_)) for s_ in systems)))
        if not free:
            hint("All of these are already included.")
            return
        a = ask("[a]ll, [n]one, [p]ick games, [l]ist, or Enter to keep this").lower()
        if not a:
            return
        if a in ("a", "all"):
            chosen.update(g["key"] for g in free)
        elif a in ("n", "none"):
            chosen.difference_update(g["key"] for g in free)
        elif a in ("l", "list"):
            tui_show_group(games, chosen, locked=locked)
        elif a in ("p", "pick"):
            while True:
                tui_show_group(games, chosen, numbered=True, locked=locked)
                b = ask("Numbers to tick or untick (e.g. 1,3,5-8), or Enter when done")
                if not b:
                    break
                try:
                    for i in parse_numbers(b, len(games)):
                        g = games[i - 1]
                        if g["key"] in locked:
                            hint("{} is {}; change that on the Systems step.".format(g["name"], locked[g["key"]]))
                        else:
                            chosen.symmetric_difference_update([g["key"]])
                except ValueError as e:
                    bad("'{}' isn't a number from 1 to {}.".format(e, len(games)))
        else:
            hint("Type a, n, p, l, or press Enter.")


def tui_art_note():
    if getattr(tui_art_note, "shown", False):  # once per run is enough
        return
    tui_art_note.shown = True
    hint("Artwork: each game's images, videos and manuals are found from the system's gamelist.xml,")
    hint("in whatever folders it points to, plus files named after the game (e.g. Game-image.png).")
    hint("Anything else you want from those systems can be ticked or added in the files check")
    hint("that follows the extras.")


def tui_pick_games(scan, share_dir, selected):
    """Pick individual games from systems that aren't fully included."""
    left = [x["name"] for x in systems_summary(scan) if x["games"] and x["name"] not in selected]
    if not left:
        return []
    print()
    info(blue("Pick individual games?") + " You can add just a few games from any system you left out:")
    hint("  " + ", ".join(left))
    hint("Press Enter to skip. Favourites, collections and saved games come next.")
    tui_art_note()
    picked, chosen = {}, []
    while True:
        print()
        a = ask("System to pick games from, or Enter to continue", completions=word_completer(left)).rstrip("/")
        if not a:
            break
        name = next((n for n in left if n.lower() == a.lower()), None)
        if not name:
            bad("'{}' isn't one of the systems you left out.".format(a))
            continue
        titles = system_titles(scan, share_dir, name)
        games = sorted(titles.values(), key=lambda g: g["name"].lower())
        keys = picked.setdefault(name, set())
        if name.lower() in ARCADE:
            warn("Arcade system: check picked games start")
            for line in textwrap.wrap(ARCADE_WARNING, max(40, width() - 4)):
                hint("  " + line)
        while True:
            size = sum(g["bytes"] for g in games if g["key"] in keys)
            info("{} of {} games picked from {}, {} with artwork".format(bold(len(keys)), len(games), name, hs(size)))
            q = ask("Search for a game (part of its name), 'picked' to review, 'none' to clear, or Enter when done")
            if not q:
                break
            if q.lower() == "none":
                keys.clear()
                continue
            hits = [g for g in games if g["key"] in keys] if q.lower() == "picked" else \
                [g for g in games if q.lower() in g["name"].lower()]
            if not hits:
                bad("No games match '{}'.".format(q))
                continue
            shown = hits[:40]
            for i, g in enumerate(shown, 1):
                mark = green("[x]") if g["key"] in keys else dim("[ ]")
                info(" {:>3}. {} {}  {}{}".format(i, mark, g["name"], dim(g["size"]),
                                                "  " + yellow(SYM["star"]) if g["fav"] else ""))
            if len(hits) > len(shown):
                hint("  {} more match; type more of the name to narrow it down.".format(len(hits) - len(shown)))
            b = ask("Numbers to tick or untick (e.g. 1,3,5-8), 'all' to tick all shown, or Enter")
            if b.lower() == "all":
                keys.update(g["key"] for g in shown)
                continue
            try:
                for i in parse_numbers(b, len(shown)):
                    k = shown[i - 1]["key"]
                    keys.symmetric_difference_update([k])
            except ValueError as e:
                bad("'{}' isn't a number from 1 to {}.".format(e, len(shown)))
        if keys:
            ok("{} game{} picked from {}".format(len(keys), "" if len(keys) == 1 else "s", name))
        else:
            picked.pop(name, None)
    for name, keys in picked.items():
        titles = system_titles(scan, share_dir, name)
        chosen += [titles[k] for k in sorted(keys)]
    return chosen


def tui_extras(scan, share_dir, selected, picked_keys=()):
    info(dim("Looking for favourites, collections and saved games..."))
    cand = find_candidates(scan, share_dir, selected)
    for w_ in cand["warnings"]:
        warn(w_)
    games, cols = cand["games"], cand["collections"]
    if not games:
        ok("No favourites, collection games or games with saves on this drive.")
        return []
    # Already included on the Systems step: shown ticked, changed only there
    locked = {}
    for g in games:
        if g["whole"]:
            locked[g["key"]] = "included with the whole {} system".format(g["system"])
        elif g["key"] in picked_keys:
            locked[g["key"]] = "picked on the Systems step"
    info("Games already included on the Systems step show ticked; you can add more from")
    info("systems you left out. Added games are copied with their artwork, and those systems")
    info("get a trimmed game list with just these games. Nothing else is ticked: choose 'a'")
    info("for all of a section, or 'p' to pick games. Each section has its own ticks: a game is")
    info("included if it's ticked in any section, so unticking it in one doesn't remove it from another.")
    tui_art_note()
    miss = sum(c["missing"] for c in cols)
    col_note = "{} collection game{} not on the drive".format(miss, "" if miss == 1 else "s") if miss else ""
    groups = [  # title, members, ticked to start with, note
        (yellow(SYM["star"]) + " Favourite games", [g for g in games if g["fav"]], lambda g: False, ""),
        ("Games in your collections", [g for g in games if g["cols"]], lambda g: False, col_note),
        ("Games with saves", [g for g in games if g["saves"] or g["srm"]], lambda g: False,
         '"In-game save only" means there\'s a save file (.srm) but no save-state screenshot: these are often left over from trying a game.' if any(g["srm"] and not g["saves"] for g in games) else ""),
    ]
    included = set()
    for title, members, start, note in groups:
        if members:
            ticks = set(g["key"] for g in members if start(g))  # this section's own ticks
            tui_group(title, members, ticks, note, locked)
            included |= ticks
        else:
            print()
            info(bold(title) + dim("  none on this drive"))
    result = [g for g in games if g["key"] in included and g["key"] not in locked]
    print()
    ok("Adding {} game{}, {}".format(len(result), "" if len(result) == 1 else "s",
                                            hs(sum(g["bytes"] for g in result))))
    arcade = sorted(set(g["system"] for g in result if g["system"].lower() in ARCADE), key=str.lower)
    if arcade:
        print()
        warn("Arcade games selected ({}): check they start".format(", ".join(arcade)))
        for line in textwrap.wrap(ARCADE_WARNING, max(40, width() - 4)):
            hint("  " + line)
        if not yes("Keep these arcade games?"):
            result = [g for g in result if g["system"].lower() not in ARCADE]
            ok("Removed the arcade games. {} extra game{} selected.".format(len(result), "" if len(result) == 1 else "s"))
    return result


def tui_destination(args, src):
    sugg = destinations(src)
    first = True
    while True:
        if args.output and first:
            raw = args.output
        else:
            opts = [(s["label"], "{}  ({} free)".format(s["folder"], s["free_h"])) for s in sugg]
            opts.append(("Somewhere else…", "type a folder or file path"))
            c = choose("Where should the image go?", opts)
            if c < len(sugg):
                folder = sugg[c]["folder"]
                name = ask("File name", "batocera.img")
                raw = os.path.join(folder, name)
            else:
                hint("Tab completes folder names.")
                raw = ask("Save the image as", os.path.join(home_ventoy(), "batocera.img"), path_completer)
        first = False
        try:
            dest = check_destination(raw, src)
        except DriveMissing as e:
            warn(str(e))
            continue
        except Fail as e:
            bad(str(e))
            continue
        if dest["exists"] and not yes("{} already exists. Replace it?".format(dest["path"]), default=False):
            continue
        ok("Saving to " + bold(dest["path"]) + dim("  ({} drive)".format(dest["fstype"])))
        if dest["create"]:
            hint("The folder {} will be created when the image is built.".format(dest["folder"]))
        if dest["ventoy"]:
            ok("That's a Ventoy drive, so the image is ready to boot as soon as it's built.")
        return dest


def tui_space(src, scan, selected, games, dest, view=None, remembered=None):
    est = estimate(src, scan, selected, games, 1, view)
    rec = est["rec"]
    info("Batocera keeps everything it writes inside the image, so it needs free space built in.")
    info("Batocera can't make the image bigger by itself, so choose enough for now. " + bold("You can resize it later") + ":")
    info("start this app again, choose Edit an existing image, then resize it.")
    info()
    info("It's used for:")
    for t in ("game saves, save states and memory cards", "screenshots and video recordings",
              "emulator settings, shader caches and temporary files",
              "downloads: themes, scraped artwork, game and content downloads",
              "Batocera updates, which are downloaded here before they're installed",
              "any games or artwork you add later from inside Batocera"):
        info("  {} {}".format(dim(SYM["dot"]), t))
    hint("Leaving room also keeps Batocera running smoothly: a full drive can cause errors and failed saves.")
    info()
    info("What this image needs (games don't grow; saves and caches do):")
    for t, v in est["rec_parts"]:
        info("  {} {}  {}".format(dim(SYM["dot"]), t, dim(v)))
    info()
    info(green("Recommended: {} GB".format(rec)) + dim("  (the above, rounded up)"))
    hint("{} Not updating Batocera from inside the image? You can leave out the update room.".format(SYM["dot"]))
    hint("{} Smaller saves drive space, but once it's full new saves can fail without warning.".format(SYM["dot"]))
    warn("Planning to add games, or download artwork, themes or other content from inside Batocera? That")
    warn("needs space on top of this, so add some now. If it runs out, grow the image later: start this app")
    warn("and choose Edit an existing image.")
    hint("{} Too much or too little? Resize it later: start this app and choose Edit an existing image.".format(SYM["dot"]))
    if dest["fstype"] in ("exfat", "ntfs", "ntfs3", "fuseblk"):
        hint("{} On exFAT or NTFS (such as a Ventoy drive) the free space uses real disk space straight away.".format(SYM["dot"]))
    while True:
        print()
        a = ask("Free space, in whole GB", remembered or rec)
        if not a.isdigit() or int(a) < 1:
            bad("Enter a whole number of 1 or more.")
            continue
        spare = int(a)
        if spare < 2:
            warn("Under 2 GB leaves very little room for saves.")
        est = estimate(src, scan, selected, games, spare, view)
        print()
        rows = [("BATOCERA partition (system)", hs(est["boot_bytes"])),
                ("Games and data being copied", hs(est["data_bytes"]))]
        if games:
            rows.append(("  of which favourites/saved games", hs(est["games_bytes"])))
        rows += [("Free space for saves and more", "{} GB".format(spare))]
        for k, v in rows:
            info("{:<34}{}".format(k, bold(v)))
        info("{:<34}{}".format("Total image size", cyan(hs(est["size"]))))
        try:  # read again each time: space may have been freed in the meantime
            dest["free"] = shutil.disk_usage(existing_parent(dest["folder"])).free
            dest["old_bytes"] = file_bytes(dest["path"])
        except OSError:
            pass
        old = dest.get("old_bytes", 0) if dest["exists"] else 0
        name = os.path.basename(dest["path"])
        info("{:<34}{}".format("Free where it's being saved", hs(dest["free"]) + (
            dim("  + {} freed by replacing {}".format(hs(old), name)) if old else "")))
        if not room_for(dest["free"], est["size"], old):
            bad("Not enough room there: about {} more is needed{}.".format(
                hs(est["size"] + SPACE_MARGIN - dest["free"] - old),
                ", even counting the space freed by replacing " + name if old else ""))
            info("To make it fit: choose less free space, or free up space on the drive (for example by deleting "
                 "files you no longer need) and then enter the amount again, which checks the free space again. "
                 "Or press Ctrl+C and start again with another location.")
            continue
        if old and not room_for(dest["free"], est["size"]):
            warn("It only fits because the old {} ({}) is replaced: there isn't room for both.".format(name, hs(old)))
        return spare, est


class StopOnCtrlC:
    """While a root worker runs: Ctrl+C asks it to stop (and its messages keep being read), instead of
    breaking out of the loop and losing what it reports while it cleans up."""

    def __init__(self, run_, bar, text):
        self.run_, self.bar, self.text = run_, bar, text

    def __enter__(self):
        def handler(*_):
            self.bar.end()
            warn(self.text)
            self.run_.cancel()
        self.old = signal.signal(signal.SIGINT, handler)
        return self

    def __exit__(self, *exc):
        signal.signal(signal.SIGINT, self.old)
        return False


def tui_build(plan, dest):
    run_ = WorkerRun(plan, gui=False)
    bar = Bar()
    result = None
    with StopOnCtrlC(run_, bar, "Stopping... (cleaning up)"):
        for ev in run_.events():
            result = tui_build_event(ev, bar, result)
    if not result:
        raise Fail("The build didn't finish.")
    return result


def tui_build_event(ev, bar, result):
    """One message from the build worker. Returns the result so far."""
    t = ev.get("t")
    if t == "progress":
        bar.update(ev["done"], ev["total"], pct=ev.get("pct", False), rate=ev.get("rate"), files=ev.get("files"))
        return result
    if t == "note":
        if not bar.shown:
            hint(ev["text"])
        return result
    bar.end()
    if t == "stage":
        info(blue("{}/{}".format(ev["n"], ev["of"])) + " " + ev["text"])
    elif t == "info":
        (ok if ev.get("level") == "ok" else warn)(ev["text"])
    elif t in ("done", "copy_failed"):
        return ev
    elif t == "cancelled":
        warn("Stopped." + (" The unfinished image was removed." if ev.get("removed") else ""))
        raise Fail("Cancelled. Your Batocera drive wasn't changed.")
    elif t == "error":
        if ev.get("removed"):
            hint("The unfinished image was removed.")
        raise Fail(ev["text"])
    return result


def tui_elevate(args):
    """Building reads every file on the drive, so the terminal version restarts itself as root (sudo or doas)."""
    print()
    info(bold("Your password is needed"))
    for line in textwrap.wrap(AUTH_TEXT, max(40, width() - 4)):
        hint("  " + line)
    try:
        prefix = elevate_prefix(gui=False)
    except Fail as e:
        bad(str(e))
        return 1
    argv = [sys.executable, SCRIPT, "--terminal", "--build-now"]
    for flag, val in (("-o", args.output), ("--disk", args.disk), ("--from-image", args.from_image)):
        if val:
            argv += [flag, os.path.abspath(val) if flag != "--disk" else val]
    if args.no_colour or not COLOUR:
        argv.append("--no-colour")
    print()
    sys.stdout.flush()
    try:
        os.execvp(prefix[0], prefix + argv)
    except OSError as e:
        bad("Couldn't restart with administrator rights: {}".format(e))
        return 1


def tui_privacy():
    """The privacy warning, before anything is read from the drive. Returns True to carry on."""
    print()
    w = max(40, width() - 6)
    warn(bold(red(PRIVACY_TITLE)))
    for line in textwrap.wrap(PRIVACY_TEXT[0], w):
        info("  " + line)
    for p in PRIVACY_POINTS:
        info("    " + SYM["dot"] + " " + p)
    for t in PRIVACY_TEXT[1:]:
        print()
        for line in textwrap.wrap(t, w):
            info("  " + (bold(line) if t is PRIVACY_TEXT[1] else line))
    print()
    return yes("I understand. Continue?", False)


def tui_write_mode(dest, est):
    """For a USB or Ventoy drive: build on this computer first, or directly on the drive?
    Returns the local image path, or None to build directly."""
    room = local_room(est["boot_bytes"], est["data_bytes"], est["size"])
    print()
    info(bold("How should the image be written to the drive?"))
    for line in textwrap.wrap("Building writes thousands of small files, which USB drives handle slowly, and an exFAT "
                              "drive (like Ventoy's) has to write out the image's empty space as well. Building on this "
                              "computer and copying one finished file is usually much quicker, and the drive is only "
                              "written to once the image is complete. If the copy fails, the finished image stays on "
                              "this computer so you can try again.", max(40, width() - 6)):
        hint("  " + line)
    opts = [("Build on this computer, then copy it to the drive" + (" (recommended)" if room["ok"] else ""),
             "needs about {} here, {} free; removed once copied".format(room["need_h"], room["free_h"]) if room["ok"]
             else "not enough space here: about {} needed, {} free".format(room["need_h"], room["free_h"])),
            ("Build directly on the drive", "no space needed here; usually slower on a USB drive")]
    c = choose("How to write it", opts, 1 if room["ok"] else 2)
    if c == 0 and not room["ok"]:
        warn("There isn't enough space on this computer, so it will be built directly on the drive.")
        return None
    return os.path.join(room["dir"], os.path.basename(dest["path"])) if c == 0 else None


def tui_copy_local(path, final, verify):
    """Copy an image built on this computer to its drive. Returns the worker's last event."""
    u = real_user()
    run_ = WorkerRun({"mode": "copy", "output": path, "final": final, "verify": verify, "owner": [u.pw_uid, u.pw_gid]},
                     gui=False)
    bar = Bar()
    events = run_.events()
    last = None
    with StopOnCtrlC(run_, bar, "Stopping the copy..."):
        for ev in events:
            t = ev.get("t")
            if t == "progress":
                bar.update(ev["done"], ev["total"], pct=ev.get("pct", False), rate=ev.get("rate"))
                continue
            if t == "note":
                if not bar.shown:
                    hint(ev["text"])
                continue
            bar.end()
            if t == "stage":
                info(blue("{}/{}".format(ev["n"], ev["of"])) + " " + ev["text"])
            elif t == "info":
                (ok if ev.get("level") == "ok" else warn)(ev["text"])
            elif t in ("copied", "copy_failed", "error", "cancelled"):
                last = ev
    return last or {"t": "error", "text": "The copy didn't finish."}


def tui_copy_failed(ev, verify):
    """The image was built on this computer, but copying it to the drive failed or was stopped.
    Returns a 'done' result after a successful retry, or None if it was kept or deleted."""
    while True:
        print()
        (warn if ev.get("cancelled") else bad)(bold(ev.get("text") or "Copying to the drive failed."))
        info("The finished image is safe on this computer: {} ({}).".format(ev["local"], ev.get("size_h", "")))
        info("Nothing unfinished was left on the drive.")
        c = choose("What now?", [("Try copying again", ev["final"]), ("Keep it for now", "it stays on this computer"),
                                 ("Delete it", "you'd need to build it again")])
        if c == 0:
            r = tui_copy_local(ev["local"], ev["final"], verify)
            if r.get("t") == "copied":
                return dict(ev, t="done", path=ev["final"], local=True)
            if r.get("t") == "copy_failed":
                ev = dict(ev, text=r.get("text"), cancelled=r.get("cancelled"))
            else:
                ev = dict(ev, text=r.get("text") or "Copying to the drive failed.", cancelled=False)
            continue
        if c == 1:
            ok("Kept: {}".format(ev["local"]))
            hint("Copy it to {} yourself, or run this app again: it offers to copy or delete it.".format(ev["final"]))
            return None
        if yes("Delete {}?".format(ev["local"]), False):
            remove_local_build(ev["local"])
            ok("Deleted. Nothing was left on this computer or the drive.")
            return None


def tui_leftovers():
    """Images built on this computer that were never copied to their drive (or unfinished ones)."""
    for b in local_builds():
        print()
        if b["complete"]:
            warn(bold("An image built on this computer is still waiting to be copied to its drive"))
            info("  {} ({} image, using {} here)".format(b["path"], b["size_h"], b["used_h"]))
            info("  Meant for {}{}".format(b["final"], "" if b["final_dir_ok"] else " (that drive isn't connected)"))
            c = choose("What would you like to do with it?", [("Copy it to the drive", ""), ("Delete it", ""),
                                                               ("Leave it for now", "")], 3 if not b["final_dir_ok"] else 1)
            if c == 0:
                if not b["final_dir_ok"]:
                    bad("The drive for {} isn't connected. Plug it in and run this again.".format(b["final"]))
                    continue
                r = tui_copy_local(b["path"], b["final"], b["verify"])
                if r.get("t") == "copied":
                    ok("Copied to {}.".format(b["final"]))
                else:
                    bad(r.get("text") or "Copying failed.")
                    hint("The image is still on this computer.")
            elif c == 1:
                remove_local_build(b["path"])
                ok("Deleted.")
        else:
            warn(bold("An unfinished image was left on this computer"))
            info("  {} (using {} here). It can't be used.".format(b["path"], b["used_h"]))
            if yes("Delete it to free the space?", True):
                remove_local_build(b["path"])
                ok("Deleted.")


def tui_report(report, result):
    """The summary after a build: did everything go as expected, and what went wrong."""
    print()
    if report["status"] == "ok":
        ok(green("Everything went as expected.") + " Nothing was skipped and nothing failed.")
    else:
        (bad if report["status"] == "bad" else warn)(bold(report["headline"]))
        hint("Everything else was copied. Fix these on your Batocera drive and build again, or add what's")
        hint("missing by editing the image.")
        for x in report["issues"][:15]:
            print("    " + (red(SYM["bad"]) if x["level"] == "error" else yellow(SYM["warn"])) + " " + x["text"])
        if len(report["issues"]) > 15:
            hint("    ...and {} more: they're all in the report.".format(len(report["issues"]) - 15))
    v = result.get("verify")
    if v:
        if v["bad_count"]:
            bad(red("{} file(s) didn't match your drive.".format(v["bad_count"])))
            warn("The drive, USB stick, port or cable may be faulty. Build again (ideally another port or cable) before relying on it.")
        else:
            ok("Copy checked: all {:,} files ({}) match your drive{}.".format(v["checked"], hs(v["bytes"]), written_note(v)))
    return report


def tui_verify(plan):
    """Check the image just built against the drive (when the check was left unticked)."""
    run_ = WorkerRun(dict(plan, mode="verify"), gui=False)
    bar = Bar()
    events = run_.events()
    result = None
    with StopOnCtrlC(run_, bar, "Stopping the check..."):
        for ev in events:
            t = ev.get("t")
            if t == "progress":
                bar.update(ev["done"], ev["total"], pct=ev.get("pct", False), rate=ev.get("rate"), files=ev.get("files"))
                continue
            bar.end()
            if t == "stage":
                info(blue("{}/{}".format(ev["n"], ev["of"])) + " " + ev["text"])
            elif t == "verified":
                result = ev["verify"]
            elif t == "cancelled":
                warn("Check stopped. The image wasn't changed.")
            elif t == "error":
                bad(ev["text"])
    return result


def games_from_keys(scan, share_dir, selected, picks, keys):
    """Game entries for remembered choices: games picked per system, plus extras by key."""
    games = {}
    for name, ks in (picks or {}).items():
        if name in scan["roms"] and name not in selected:
            titles = system_titles(scan, share_dir, name)
            for k in ks:
                if k in titles:
                    games[k] = titles[k]
    if keys:
        for g in find_candidates(scan, share_dir, selected)["games"]:
            if g["key"] in keys and not g.get("whole"):
                games.setdefault(g["key"], g)
    return list(games.values())


def tui_files(scan, share_dir, selected, games, overrides=None, adds=None):
    """The Files step in the terminal: browse SHARE, tick or untick anything, add files.
    Returns (overrides, adds)."""
    ov, adds = dict(overrides or {}), list(adds or [])
    base = PlanView(scan, share_dir, selected, games)
    path, q = "", None
    mark = {"in": green("[x]"), "out": red("[ ]"), "partial": yellow("[-]"), "empty": dim("[.]")}
    info("Every file and folder on SHARE, and whether it goes into the image. " + green("[x]") + " going in, " +
         yellow("[-]") + " partly, " + red("[ ]") + " left out, " + dim("[.]") + " just the empty folder.")

    def planned(it):
        return base.dir_state(it["path"]) if it["dir"] else ("in" if base.effective(it["path"], False) else "out")

    def toggle(it):
        p, val = it["path"], it["state"] in ("out", "empty")
        for k in [k for k in ov if k.startswith(p + "/")]:  # the whole folder follows
            del ov[k]
        anc, a = None, p
        while "/" in a:
            a = a.rsplit("/", 1)[0]
            if a in ov:
                anc = ov[a]
                break
        was = planned(it) if anc is None else ("in" if anc else "out")
        was = "out" if was == "empty" else was
        if (val and was == "in") or (not val and was == "out"):
            ov.pop(p, None)  # back to what the earlier steps chose
        else:
            ov[p] = val

    while True:
        view = PlanView(scan, share_dir, selected, games, ov, adds)
        try:
            items, more = view.search(q) if q else (view.listing(path), False)
        except Fail as e:
            bad(str(e))
            q = None
            continue
        print()
        info(bold("Search: '{}'".format(q) if q else "SHARE/" + path) + dim("   {} item(s)".format(len(items))))
        shown = items[:200]
        for i, it in enumerate(shown, 1):
            tags = (yellow(" changed") if it.get("changed") else "") + (cyan(" added from " + it["src"]) if it.get("added") else "") + \
                   (dim(" picked game") if it.get("extra") else "") + \
                   (dim(" listed in a gamelist.xml") if it.get("ref") else "")
            where = dim("  in " + it["path"].rsplit("/", 1)[0]) if q and it.get("path") and "/" in it["path"] else ""
            info(" {:>3}. {} {}{}  {}{}{}".format(i, mark[it["state"]], it["name"], "/" if it["dir"] else "",
                                                 dim(it.get("size_h") or ""), tags, where))
        if len(items) > len(shown):
            hint("  {} more: search to narrow it down.".format(len(items) - len(shown)))
        if ov or adds:
            hint("{} change(s), {} added from your computer.".format(len(ov), len(adds)))
        a = ask("Number to open a folder · t 1,3 tick/untick · a PATH add here · r N remove an addition · "
                "/text search · .. up · u undo all · Enter when done")
        if not a:
            return ov, adds
        if a == "..":
            q = None
            path = path.rsplit("/", 1)[0] if "/" in path else ""
        elif a.startswith("/"):
            q = a[1:].strip() or None
        elif a == "u":
            if (ov or adds) and yes("Undo all changes on this step?", False):
                ov, adds = {}, []
        elif a[:2] in ("t ", "r ") or a[:2] == "a ":
            cmd, arg = a[0], a[2:].strip()
            if cmd == "a":
                src = expand_path(arg)
                if not os.path.exists(src):
                    bad("Not found: " + src)
                elif not os.access(src, os.R_OK):
                    bad("You don't have permission to read " + src)
                else:
                    adds.append({"src": src, "dest": path})
                    ok("Added {} to SHARE/{}. It's copied in when the image is built.".format(src, path))
                continue
            try:
                nums = parse_numbers(arg, len(shown))
            except ValueError as e:
                bad("'{}' isn't a number from 1 to {}.".format(e, len(shown)))
                continue
            for n in sorted(nums, reverse=True):
                it = shown[n - 1]
                if cmd == "r":
                    if it.get("added"):
                        adds.pop(it["add_index"])
                    else:
                        bad("{} wasn't added from your computer.".format(it["name"]))
                elif it.get("added"):
                    bad("{} is added from your computer: use r {} to remove it.".format(it["name"], n))
                else:
                    toggle(it)
        elif a.isdigit() and 1 <= int(a) <= len(shown):
            it = shown[int(a) - 1]
            if it["dir"] and not it.get("added"):
                path, q = it["path"], None
            else:
                hint("That's a file: use t {} to tick or untick it.".format(a))
        else:
            bad("Didn't understand that.")


def tui_editor_call(ed, op, **kw):
    """Run one editor request with a progress bar. Ctrl+C asks it to stop cleanly."""
    res = {}

    def work():
        try:
            res["r"] = ed.call(op, **kw)
        except Fail as e:
            res["e"] = e
    th = threading.Thread(target=work, daemon=True)
    th.start()
    bar, stage = Bar(), None
    while th.is_alive():
        try:
            th.join(0.2)
            if ed.stage and ed.stage != stage:
                bar.end()
                hint(ed.stage)
                stage = ed.stage
            if ed.progress:
                bar.update(ed.progress[0], ed.progress[1], rate=ed.rate, files=ed.files)
        except KeyboardInterrupt:
            bar.end()
            warn("Stopping...")
            ed.cancel()
    bar.end()
    if "e" in res:
        raise res["e"]
    return res.get("r")


def tui_backup(ed, state, dest=None):
    dest = expand_path(dest or ask("Folder for the backup", state.get("dest") or default_backup_dir()))
    r = tui_editor_call(ed, "backup", dest=dest)
    state["dest"], state["backed_up"] = dest, True
    ok("Saves backed up: {:,} files in {} ({})".format(r["files"], r["path"], r["size_h"]))
    return r


def tui_offer_backup(ed, state, what, risk):
    """Before something that could lose saves: back up first, carry on, or stop. True = go ahead."""
    if state.get("backed_up"):  # backed up already this session: still ask before going ahead
        warn(risk)
        return yes("{}? (your saves were backed up earlier, to {})".format(what, state.get("dest")), False)
    warn(risk)
    c = choose("Back up the image's saves first?", [("Back up, then " + what.lower(), "recommended"),
                                                    (what + " without a backup", ""), ("Cancel", "")])
    if c == 2:
        return False
    if c == 0:
        try:
            tui_backup(ed, state)
        except Fail as e:
            bad("The backup didn't finish, so nothing else was done: {}".format(e))
            return False
    return True


def tui_sync(ed, state):
    drives = detect_drives()
    opts = [("{} · {}".format(d["model"], hs(d["size"])), "SHARE is {}".format(d["share"])) for d in drives]
    opts.append(("Type the drive's SHARE folder", "e.g. /run/media/you/SHARE"))
    info(bold("Sync saves with your Batocera drive") + ": the newest copy of each save is copied across. Nothing is ever")
    info("deleted (a save deleted on one side comes back from the other), and you'll see what would change first.")
    c = choose("Which drive?", opts)
    spec = {"dev": drives[c]["share"]} if c < len(drives) else {"path": expand_path(ask("SHARE folder"))}
    info(dim("Comparing saves..."))
    pv = ed.call("sync_preview", drive=spec)
    td, ti = pv["to_drive"], pv["to_image"]
    if not td["files"] and not ti["files"]:
        ok("Already in sync: the image and the drive have the same saves.")
        return
    for label, x in (("Image -> drive", td), ("Drive -> image", ti)):
        info("{:<16}{}".format(label, "{} new, {} newer replacing an older copy ({})".format(x["new"], x["replace_count"], x["bytes_h"]) if x["files"] else dim("nothing")))
    reps = [("drive", x) for x in td["replace"]] + [("image", x) for x in ti["replace"]]
    for where, x in reps[:15]:
        hint("  replaced in the {}: {} (copy from {} -> newer from {})".format(
            where, x["path"], time.strftime("%Y-%m-%d %H:%M", time.localtime(x.get("old_mtime", 0))),
            time.strftime("%Y-%m-%d %H:%M", time.localtime(x.get("new_mtime", 0)))))
    if len(reps) > 15:
        hint("  ...and {} more".format(len(reps) - 15))
    d = choose("Which way?", [("Both ways", "each save's newest copy wins (recommended)"),
                              ("Only image -> drive", ""), ("Only drive -> image", ""), ("Cancel", "")])
    if d == 3:
        return
    direction = ("both", "to_drive", "to_image")[d]
    backup = yes("Back up both saves folders first? (recommended: {} and {})".format(pv["image_saves_h"], pv["drive_saves_h"]))
    if not backup:
        warn("Without a backup, only the saves that get replaced are kept. If something goes wrong part-way")
        warn("(a power cut, or the drive being unplugged) there's no complete copy to go back to.")
        if not yes("Sync without a backup?", False):
            backup = True
    dest = expand_path(ask("Folder for the backup and replaced saves", state.get("dest") or default_backup_dir()))
    r = tui_editor_call(ed, "sync", drive=spec, direction=direction, backup=backup, dest=dest)
    state["dest"] = dest
    state["backed_up"] = state.get("backed_up") or backup
    ok("Synced: {} save(s) copied to the drive, {} into the image.".format(r["to_drive"], r["to_image"]))
    if r["backups"] or r["replaced"]:
        info("Backups and replaced saves are in " + bold(r["folder"]))


def tui_edit(args):
    """Edit an existing image in the terminal."""
    step(1, "Choosing the image", 2)
    imgs = find_images()
    opts = [("{}".format(x["name"]), "{} · {} · {}".format(x["size_h"], x["where"], x["folder"])) for x in imgs[:15]]
    opts.append(("Type the path to an image", ""))
    c = choose("Which image?", opts)
    path = imgs[c]["path"] if c < len(imgs[:15]) else expand_path(ask("Path to the .img file"))
    if not os.path.isfile(path):
        raise Fail("Image not found: " + path)
    if os.access(path, os.R_OK):  # otherwise the editor checks it, as root
        try:
            find_share_partition(path)
        except Fail as e:
            raise Fail("{} doesn't look like a Batocera image: {}".format(path, e))
    hint("Opening an image needs administrator rights, because it's attached like a drive.")
    ed = EditorRun(path, gui=False)
    info_ = ed.wait_ready()
    if info_.get("batocera"):
        ok("Batocera {} image".format(info_["batocera"]))
    st = storage_of(path)
    if st["usb"]:
        warn("This image is on a USB drive{}. Saves and a few games are fine to change here; for big jobs".format(
            " (" + st["model"] + ")" if st["model"] else ""))
        warn("(shrinking, growing a lot, thousands of small files), it's quicker to close it, copy the image to your")
        warn("computer yourself, run this again on the copy, then copy it back over the original.")
    for line in textwrap.wrap(EDIT_PRIVACY_NOTE, max(40, width() - 6)):
        hint("  " + line)
    state = {"dest": default_backup_dir()}
    cwd, q = "", None

    def idle_lock():
        res = ed.close()
        ok("The image was closed safely{}.".format("" if res.get("fsck") is not False else " (its check reported problems)"))

    def idle_unlock():
        info("Opening the image again...")
        ed.reopen()
    TUI_IDLE.update(on=real_user().pw_uid != 0, lock=idle_lock, unlock=idle_unlock)
    step(2, "Editing " + info_["name"], 2)
    help_ = ("Number to open a folder · .. up · /text search · add PATH... · get 1,3 [FOLDER] copy out · rm 1,3 delete · "
             "mkdir NAME · backup · sync · resize · q close")
    try:
        while True:
            try:
                r = ed.call("search", q=q) if q else ed.call("list", path=cwd)
            except Fail as e:
                bad(str(e))
                q = None
                continue
            items = r["items"]
            if not q:
                for it in items:
                    it["path"] = (cwd + "/" if cwd else "") + it["name"]
            i_ = ed.call("info")
            print()
            info(bold("Search: '{}'".format(q) if q else "SHARE/" + cwd) + dim("   {} free of {}".format(i_["free_h"], i_["total_h"])))
            shown = items[:200]
            for n, it in enumerate(shown, 1):
                size = ("{} items".format(it["count"]) if it.get("count") is not None else "") if it["dir"] else it.get("size_h", "")
                where = dim("  in " + it["path"].rsplit("/", 1)[0]) if q and "/" in it["path"] else ""
                info(" {:>3}. {}{}  {}{}".format(n, it["name"], "/" if it["dir"] else "", dim(size), where))
            if len(items) > len(shown) or r.get("more"):
                hint("  More not shown: search to narrow it down.")
            a = ask(help_)
            if a in ("q", "quit", "close", "exit"):
                break
            if not a:
                continue
            word, _, arg = a.partition(" ")
            arg = arg.strip()
            try:
                if a == "..":
                    q = None
                    cwd = cwd.rsplit("/", 1)[0] if "/" in cwd else ""
                elif a.startswith("/"):
                    q = a[1:].strip() or None
                elif a.isdigit() and 1 <= int(a) <= len(shown):
                    it = shown[int(a) - 1]
                    if it["dir"]:
                        cwd, q = it["path"], None
                    else:
                        hint("That's a file: use get {} to copy it out, or rm {} to delete it.".format(a, a))
                elif word == "add" and arg:
                    srcs = [expand_path(x) for x in shlex.split(arg)]
                    r2 = tui_editor_call(ed, "add", srcs=srcs, dest=cwd)
                    ok("Added {} item(s) ({}) to SHARE/{}".format(r2["added"], hs(r2["bytes"]), cwd))
                elif word in ("get", "rm") and arg:
                    nums, _, rest = arg.partition(" ")
                    picked_ = [shown[n - 1]["path"] for n in sorted(parse_numbers(nums, len(shown)))]
                    if word == "get":
                        dest = expand_path(rest.strip() or ask("Folder to copy into", real_user().pw_dir))
                        r2 = tui_editor_call(ed, "extract", paths=picked_, dest=dest)
                        ok("Copied {} item(s) ({}) to {}".format(r2["copied"], hs(r2["bytes"]), r2["dest"]))
                    else:
                        for p_ in picked_[:10]:
                            hint("  " + p_)
                        if any(p_ == "saves" or p_.startswith("saves/") for p_ in picked_):
                            go = tui_offer_backup(ed, state, "Delete", "You're deleting saves. Deleted files can't be brought back.")
                        else:
                            go = yes("Delete {} item(s)? Folders go with everything in them; this can't be undone.".format(len(picked_)), False)
                        if go:
                            ok("Deleted {} item(s)".format(ed.call("delete", paths=picked_)["deleted"]))
                elif word == "mkdir" and arg:
                    ed.call("mkdir", path=cwd, name=arg)
                    ok("Created " + arg)
                elif word == "backup":
                    tui_backup(ed, state, arg or None)
                elif word == "sync":
                    tui_sync(ed, state)
                elif word == "resize":
                    ri = ed.call("resize_info")
                    if not ri["last"]:
                        raise Fail("This image can't be resized: SHARE isn't its last partition.")
                    info("The image file is {} with {} free inside. Keep at least 0.5 GB free.".format(ri["image_size_h"], ri["free_h"]))
                    want = float(ask("Free space you want, in GB", "{:.1f}".format(ri["free"] / GIB)))
                    diff = want * GIB - ri["free"]
                    if abs(diff) < 32 * MIB:
                        info("That's about what it has now.")
                        continue
                    info("The image file would be about {} ({} {}).".format(hs(ri["image_size"] + diff), "growing by" if diff > 0 else "shrinking by", hs(abs(diff))))
                    if diff < 0:
                        go = tui_offer_backup(ed, state, "Shrink", "Shrinking moves data around inside the image; a power cut part-way could damage it.")
                    else:
                        go = yes("Grow the image?")
                    if go:
                        r2 = tui_editor_call(ed, "resize", free=int(want * GIB))
                        ok("The image is now {} (was {}), with {} free inside.".format(r2.get("new_h"), r2.get("old_h"), r2["info"]["free_h"])
                           if not r2.get("unchanged") else "Nothing needed changing.")
                elif word in ("help", "?"):
                    hint(help_)
                else:
                    bad("Didn't understand that. " + help_)
            except ValueError as e:
                bad("'{}' isn't a number in the list.".format(e))
            except Fail as e:
                bad(str(e))
    except KeyboardInterrupt:
        print()
        warn("Closing the image...")
    except IdleStopped as e:
        print()
        bad(str(e))
        return 1
    finally:
        TUI_IDLE.update(on=False, lock=None, unlock=None)
    res = ed.close()
    if res.get("fsck") is False:
        warn("The image was closed, but its check reported problems:\n" + (res.get("fsck_text") or ""))
    else:
        ok("The image was closed and checked. It's ready to boot.")
    return 0


def tui_main(args):
    global COLOUR
    if args.no_colour:
        COLOUR = False
    welcome_tui()
    if not args.build_now:
        try:
            tui_leftovers()
        except KeyboardInterrupt:
            print()
        except Fail as e:
            bad(str(e))
    print()
    if args.build_now:  # restarted with administrator rights to build
        mode = 0
        TUI_IDLE["on"] = os.geteuid() == 0 and real_user().pw_uid != 0
    else:
        mode = choose("What would you like to do?", [
            ("Build a new image", "from your Batocera USB drive"),
            ("Edit an existing image", "add or remove files, back up or sync saves, resize"),
            ("Quit", "")])
    if mode == 2:
        return 0
    if mode == 0 and os.geteuid() != 0:
        return tui_elevate(args)
    if mode == 1:
        try:
            tui_check()
            return tui_edit(args)
        except KeyboardInterrupt:
            print()
            warn("Stopped by Ctrl+C.")
            return 130
        except Fail as e:
            print()
            bad(red(str(e)))
            return 1
    mounts = Mounts()
    try:
        step(1, "Checking your system")
        tui_check()

        step(2, "Finding your Batocera drive")
        src = tui_source(args, mounts)
        if not tui_privacy():
            mounts.cleanup()
            info("Stopped. Nothing was read from your drive or written anywhere.")
            return 0

        step(3, "Choosing game systems")
        tty = sys.stdout.isatty()

        def prog(n):
            if tty:
                sys.stdout.write("\r  Scanning SHARE... {:,} files".format(n))
                sys.stdout.flush()
        scan = scan_share(src.share_dir, prog)
        if tty:
            sys.stdout.write("\r\033[K")
        ok("Scanned {:,} files and folders on SHARE".format(scan["seen"]) +
           (" · Batocera {}".format(scan["batocera"]) if scan.get("batocera") else ""))
        key = source_key(src)
        rem = load_choices(key)
        ov, adds, verify, picks_ = {}, [], False, {}
        if rem:
            print()
            info(blue("You've built an image from this drive before") + ": {} on {}.".format(
                os.path.basename(rem.get("image") or "") or "an image", time.strftime("%Y-%m-%d", time.localtime(rem.get("saved", 0)))))
            if not yes("Start from the same choices (systems, games, extras, file changes, free space)?"):
                rem = None
        if rem:
            names = set(x["name"] for x in systems_summary(scan) if x["games"])
            selected = [n for n in rem.get("selected") or [] if n in names]
            sel = rem.get("sel") or {}
            keys = set(sel.get("fav") or []) | set(sel.get("col") or []) | set(sel.get("sav") or [])
            picks_ = {n: list(ks) for n, ks in (rem.get("picks") or {}).items() if n in names and n not in selected}
            games = games_from_keys(scan, src.share_dir, selected, picks_, keys)
            ov = dict(rem.get("overrides") or {})
            adds = [a for a in rem.get("adds") or [] if os.path.exists(a.get("src", ""))]
            verify = bool(rem.get("verify"))
            ok("Using {} system(s) and {} extra game(s) from last time.".format(len(selected), len(games)))
            if yes("Change the systems or games?", False):
                rem = None
        if not rem:
            selected = tui_systems(scan)
            picked = tui_pick_games(scan, src.share_dir, selected)
            picks_ = {}
            for g in picked:
                picks_.setdefault(g["system"], []).append(g["key"])

            step(4, "Favourites, collections and saved games")
            extras = tui_extras(scan, src.share_dir, selected, set(g["key"] for g in picked))
            games = list(dict((g["key"], g) for g in picked + extras).values())  # one entry per game

        print()
        if ov or adds:
            info("{} file change(s) and {} item(s) added from your computer, from last time.".format(len(ov), len(adds)))
        if yes("Check or change individual files before building (add your own, leave things out)?", False):
            ov, adds = tui_files(scan, src.share_dir, selected, games, ov, adds)
        view = PlanView(scan, src.share_dir, selected, games, ov, adds) if (ov or adds) else None

        step(5, "Where to save the image")
        if rem and rem.get("folder"):
            hint("Last time: " + os.path.join(rem["folder"], rem.get("name") or "") +
                 (" (that drive isn't connected)" if missing_drive(rem["folder"]) else ""))
        dest = tui_destination(args, src)

        step(6, "Free space for saves and more")
        spare, est = tui_space(src, scan, selected, games, dest, view, (rem or {}).get("spare"))

        local = None
        if dest["ventoy"] or storage_of(dest["folder"])["usb"]:
            local = tui_write_mode(dest, est)
        if dest["exists"]:
            notes = replace_notes(os.path.basename(dest["path"]), room_for(dest["free"], est["size"]))
            for line in textwrap.wrap(notes["local" if local else "direct"], max(40, width() - 6)):
                hint("  " + line)

        step(7, "Building the image")
        info("{:<14}{}".format("From", bold(src.label)))
        info("{:<14}{}".format("To", bold(dest["path"])))
        info("{:<14}{}".format("Systems", "{} included".format(len(selected))))
        info("{:<14}{}".format("Extra games", "{} game{}".format(len(games), "" if len(games) == 1 else "s") if games else dim("none")))
        info("{:<14}{}".format("Free space", "{} GB".format(spare)))
        info("{:<14}{}".format("Image size", cyan(hs(est["size"]))))
        if view:
            info("{:<14}{}".format("Your changes", "{} file change(s), {} added from your computer".format(len(ov), len(adds))))
        if est.get("problems"):
            print()
            warn("{} thing(s) to know before building (everything else is copied; they're listed again at the end):".format(
                len(est["problems"])))
            for x in est["problems"][:10]:
                hint("  " + (SYM["bad"] if x["level"] == "error" else SYM["warn"]) + " " + x["text"])
            if len(est["problems"]) > 10:
                hint("  ...and {} more.".format(len(est["problems"]) - 10))
        print()
        hint("Checking the copy reads every file back from the image and compares it with your drive. It catches")
        hint("faulty USB sticks, ports or cables, but takes about as long again as the copy.")
        verify = yes("Check the copy afterwards?", verify)
        if not yes("Start building?"):
            raise Fail("Stopped before building. Nothing was written.")
        if dest["create"]:
            makedirs_as_user(dest["folder"])
        if local:
            makedirs_as_user(os.path.dirname(local))
            local = unique_path(local)
        plan = make_plan(src, scan, selected, games, local or dest["path"], spare, view)
        if local:
            plan["final"] = dest["path"]
        plan["verify"] = verify
        ctx = report_context(src.label, scan, selected, games, plan, view)
        mounts.cleanup()  # the build mounts what it needs itself
        hint("Building needs administrator rights to read and write disks.")
        t0 = time.time()
        result = tui_build(plan, dest)
        while result.get("t") == "copy_failed":
            result = tui_copy_failed(result, verify)
            if not result:
                mounts.cleanup()
                return 0
        picked_keys = set(k for ks in picks_.values() for k in ks)
        keys_ = [g["key"] for g in games if g["key"] not in picked_keys]  # favourites, collections and saves
        save_choices(key, {"selected": selected, "picks": picks_, "sel": {"fav": keys_, "col": keys_, "sav": keys_},
                           "overrides": ov, "adds": adds, "spare": spare, "folder": os.path.dirname(dest["path"]),
                           "name": os.path.basename(dest["path"]), "verify": verify, "image": result["path"]})
        if time.time() - t0 >= 30:
            notify("Image ready", "Your Batocera image has been built.")
            sys.stdout.write("\a")
    except KeyboardInterrupt:
        print()
        warn("Stopped by Ctrl+C. Nothing was built.")
        mounts.cleanup()
        return 130
    except IdleStopped as e:
        print()
        bad(str(e))
        mounts.cleanup()
        return 1
    except Fail as e:
        print()
        bad(red(str(e)))
        mounts.cleanup()
        return 1
    mounts.cleanup()
    print()
    print(green(SYM["line"] * width()))
    print(green("  {} Image ready: ".format(SYM["ok"])) + bold(result["path"]) + "  " + dim(hs(result["size"])))
    print(green(SYM["line"] * width()))
    report = tui_report(build_report(ctx, result), result)
    if not result.get("verify"):
        print()
        hint("The copy wasn't checked against your drive ('Check the copy afterwards' was left unticked).")
        hint("You can still do it: it reads every file back and compares it. Keep your Batocera drive plugged in.")
        if yes("Check the copy now?", False):
            v = tui_verify(plan)
            if v:
                result["verify"] = v
                report = tui_report(build_report(ctx, result), result)
    print()
    rpath = os.path.splitext(result["path"])[0] + "-report.txt"
    if yes("Save a full report (problems and what went in) as {}?".format(os.path.basename(rpath)), report["status"] != "ok"):
        try:
            with open(rpath, "w", encoding="utf-8") as f:
                f.write(report["text"])
            u = real_user()
            if os.geteuid() == 0:
                os.chown(rpath, u.pw_uid, u.pw_gid)
            ok("Report saved: " + rpath)
        except OSError as e:
            bad("Couldn't save the report: {}".format(e.strerror or e))
    on_ventoy = bool(dest["ventoy"])
    info("Next:")
    n = 1
    if not on_ventoy:
        info("  {}. Copy it to your Ventoy drive (needs {} free; not a FAT32 partition).".format(n, hs(result["size"])))
        n += 1
    info("  {}. {} before booting the image:".format(n, yellow("Unplug the original Batocera drive")))
    info("     both have the same labels, and Batocera could use the wrong one.")
    info("  {}. Boot it from Ventoy, make a save, reboot and check the save is still there.".format(n + 1))
    print()
    for line in textwrap.wrap(SPLASH_NOTE, max(40, width() - 4)):
        hint(line)
    hint("Your Batocera drive was unmounted, so it's safe to unplug. Keep it until the image works.")
    if not launcher_installed() and os.environ.get("DISPLAY", os.environ.get("WAYLAND_DISPLAY")):
        print()
        if yes("Add this tool to your app menu so you can start it with a click next time?"):
            try:
                ok("Added to your app menu as 'Batocera to Ventoy' ({})".format(install_launcher()))
            except OSError as e:
                warn("Couldn't add it: {}".format(e))
    print()
    return 0


def find_images():
    """Batocera images on a Ventoy drive, in the home folder, Downloads and Desktop: newest first."""
    found, seen = [], set()

    def look(folder, depth, where, ventoy=False):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                if e.is_file() and e.name.lower().endswith(".img") and e.stat().st_size > 64 * MIB:
                    rp = os.path.realpath(e.path)
                    if rp not in seen:
                        seen.add(rp)
                        st = e.stat()
                        found.append({"path": e.path, "name": e.name, "folder": folder, "where": where,
                                      "size_h": hs(st.st_size), "mtime": int(st.st_mtime), "ventoy": ventoy})
                elif e.is_dir(follow_symlinks=False) and depth > 0:
                    look(e.path, depth - 1, where, ventoy)
            except OSError:
                continue
    for v in ventoy_details():
        look(v["root"], 2, "Ventoy drive ({})".format(v["root"]), True)
    home = real_user().pw_dir
    for sub, label in (("", "Home folder"), ("Ventoy", "Ventoy folder"), ("Downloads", "Downloads"), ("Desktop", "Desktop")):
        look(os.path.join(home, sub), 0 if not sub else 1, label)
    found.sort(key=lambda x: (not x["ventoy"], -x["mtime"]))
    return found[:50]


def notify(title, body):
    """A desktop notification, where the system can show one. Returns True if one was sent."""
    if not shutil.which("notify-send"):
        return False
    cmd = ["notify-send", "-a", APP, "-i", "media-removable", title, body]
    if os.geteuid() == 0:  # running as root for the user: send it to their desktop, as them
        u = real_user()
        if u.pw_uid == 0 or not shutil.which("runuser"):
            return False
        cmd = ["runuser", "-u", u.pw_name, "--", "env",
               "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{}/bus".format(u.pw_uid)] + cmd
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def sparse_ok(folder):
    """Whether this folder's filesystem stores empty space for free (sparse files), like ext4, btrfs and
    xfs. exFAT (a Ventoy drive's usual format), FAT and some others have to write every byte of it."""
    try:
        fd, probe = tempfile.mkstemp(prefix=".b2v-probe-", dir=folder)
    except OSError:
        return True
    try:
        os.ftruncate(fd, 32 * MIB)
        os.lseek(fd, 32 * MIB - 4096, os.SEEK_SET)
        os.write(fd, b"\0" * 4096)
        os.fsync(fd)
        return os.fstat(fd).st_blocks * 512 < 8 * MIB
    except OSError:
        return True
    finally:
        os.close(fd)
        try:
            os.remove(probe)
        except OSError:
            pass


def drop_caches(*paths):
    """Forget cached copies (as root), so a check reads what's really on the disk."""
    try:
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("1\n")
    except OSError:
        pass
    drop = getattr(os, "posix_fadvise", None)
    for p in paths:
        if drop:
            try:
                with open(p, "rb") as f:
                    drop(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass


def local_build_dir():
    """Where images are built on this computer before being copied to a USB or Ventoy drive."""
    return os.path.join(real_user().pw_dir, ".cache", "batocera-to-ventoy", "builds")


def local_builds():
    """Images built on this computer that haven't been copied to their drive (or unfinished ones)."""
    res = []
    for img in sorted(glob.glob(os.path.join(local_build_dir(), "*.img"))):
        try:
            st = os.stat(img)
        except OSError:
            continue
        meta = {}
        try:
            with open(img + ".json") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            pass
        final = meta.get("final") or ""
        res.append({"path": img, "name": os.path.basename(img), "size": st.st_size, "size_h": hs(st.st_size),
                    "used_h": hs(st.st_blocks * 512), "complete": bool(final), "final": final,
                    "final_dir_ok": bool(final) and os.path.isdir(os.path.dirname(final)),
                    "built": meta.get("built") or int(st.st_mtime), "verify": bool(meta.get("verify"))})
    return res


def in_local_builds(path):
    """True if path is an image in the local build folder (so it may be deleted or copied from there)."""
    d = os.path.realpath(local_build_dir())
    p = os.path.realpath(path or "")
    return p.endswith(".img") and os.path.dirname(p) == d and os.path.isfile(p)


def local_room(est_boot, est_data, size):
    """Free space on this computer for building there, and roughly how much a build needs (Linux
    filesystems store the image's empty space for free, so it's about the size of what's copied)."""
    d = local_build_dir()
    top = d
    while not os.path.isdir(top):
        top = os.path.dirname(top)
    free = shutil.disk_usage(top).free
    need = est_boot + int(est_data * 1.05) + 256 * MIB
    if not sparse_ok(top):
        need = size + 64 * MIB
    return {"dir": d, "free": free, "free_h": hs(free), "need": need, "need_h": hs(need), "ok": free >= need}


def remove_local_build(path):
    for p in (path, path + ".json"):
        try:
            os.remove(p)
        except OSError:
            pass


def makedirs_as_user(folder):
    """Create folder and any missing parents; when running as root, each one created is given to the
    person, so root never leaves a folder in their home that they can't use (~/.config, say)."""
    if missing_drive(folder):
        raise Fail("The drive for {} isn't connected. Plug it in, or choose another location.".format(folder))
    missing = []
    d = os.path.abspath(folder)
    while d and not os.path.isdir(d):
        missing.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    os.makedirs(folder, exist_ok=True)
    if os.geteuid() == 0:
        u = real_user()
        for d in missing:
            try:
                os.chown(d, u.pw_uid, u.pw_gid)
            except OSError:
                pass


def choices_file():
    return os.path.join(real_user().pw_dir, ".config", "batocera-to-ventoy", "choices.json")


def source_key(src):
    """Identifies a Batocera drive between runs: its SHARE's UUID, or the image or folder path."""
    if src.kind == "image":
        return "image:" + os.path.realpath(src.boot_path)
    if src.share_dev:
        uuid = run(["lsblk", "-dno", "UUID", src.share_dev], check=False).stdout.strip()
        if uuid:
            return "uuid:" + uuid
    return "path:" + os.path.realpath(src.share_dir or "")


def load_choices(key):
    try:
        with open(choices_file()) as f:
            data = json.load(f)
        c = data.get(key)
        return c if isinstance(c, dict) and not c.get("forgotten") else None
    except (OSError, ValueError, AttributeError):
        return None


def save_choices(key, choices):
    """Remember what was chosen for this drive (the last 20 drives are kept)."""
    path = choices_file()
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data[key] = dict(choices, saved=int(time.time()))
    keep = sorted(data, key=lambda k: data[k].get("saved", 0) if isinstance(data[k], dict) else 0)[-20:]
    data = {k: data[k] for k in keep}
    try:
        makedirs_as_user(os.path.dirname(path))
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, path)
        if os.geteuid() == 0:
            u = real_user()
            os.chown(path, u.pw_uid, u.pw_gid)
    except OSError:
        pass


def default_backup_dir():
    return os.path.join(real_user().pw_dir, "Batocera save backups")


NOTIFY = {"build": ("Image ready", "Your Batocera image has been built."),
          "verify": ("Copy check finished", "Your image was checked against your Batocera drive."),
          "copy": ("Copy finished", "Your image was copied to the drive."),
          "edit_add": ("Copy finished", "Your files were added to the image."),
          "edit_extract": ("Copy finished", "Files were copied to your computer."),
          "edit_resize": ("Resize finished", "The image was resized."),
          "edit_backup": ("Backup finished", "The image's saves were backed up."),
          "edit_sync": ("Saves synced", "Saves were synced between the image and your drive.")}


# ======================================================================
# Graphical interface (served locally, opened in your web browser)
# ======================================================================
try:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn
except ImportError:  # pragma: no cover
    HTTPServer = None


class WebApp:
    def __init__(self, args):
        self.args = args
        self.token = secrets.token_urlsafe(18)
        self.lock = threading.Lock()
        self.task = {"kind": None, "running": False}
        self.src = self.scan = self.cand = None
        self.mounts = Mounts()
        self.worker = None
        self.last_ping = time.time()
        self.building = False
        self.editor = None
        self.src_key = None
        self.last_build = None  # plan, report context and result of the last build, for checking the copy later
        self.session = None     # RootSession: the drive work, done as root after one password prompt
        self.pending_copy = None  # a build made on this computer whose copy to the drive didn't finish
        self.last_active = time.time()  # the person's last click or key press (reported by the page)
        self.locked = None  # set when administrator access was closed after inactivity
        self.kept = {}      # results kept from a session closed for inactivity (to check or copy later)
        self.seen = False
        self.quit = threading.Event()

    # ---- background tasks -------------------------------------------
    def start_task(self, kind, fn):
        with self.lock:
            if self.task.get("running"):
                raise Fail("Please wait for the current step to finish.")
            self.task = {"kind": kind, "running": True, "log": [], "progress": None, "text": "", "rate": None, "files": None}

        def runner():
            t0, failed = time.time(), None
            try:
                result = fn(self.update)
                self.update(running=False, result=result)
            except Fail as e:
                failed = str(e)
                self.update(running=False, error=failed)
            except Exception as e:
                failed = "Unexpected error: {!r}".format(e)
                self.update(running=False, error=failed)
            if kind in NOTIFY and time.time() - t0 >= 30:  # long jobs: let the user know, wherever they are
                title, body = NOTIFY[kind]
                if failed and failed.startswith(("Stopped", "Cancelled")):
                    return
                sent = notify(title if not failed else "That didn't finish", body if not failed else failed[:200])
                self.update(notified=sent, notify_title=title if not failed else "That didn't finish")
        threading.Thread(target=runner, daemon=True).start()
        return {"ok": True}

    def update(self, **kw):
        with self.lock:
            log = kw.pop("log", None)
            if log:
                self.task.setdefault("log", []).append(log)
            self.task.update(kw)

    def api_task(self, data):
        with self.lock:
            return copy.deepcopy(self.task)

    # ---- setup ---------------------------------------------------------
    def api_init(self, data):
        missing = missing_tools()
        cmds, note = install_plan(missing)
        return {"app": APP, "version": VERSION, "distro": distro_name(), "python": sys.version.split()[0],
                "missing": missing, "install": [" ".join(c) for c in cmds] if cmds else [],
                "install_note": note, "can_install": bool(cmds) and (os.geteuid() == 0 or bool(shutil.which("pkexec"))),
                "launcher": launcher_installed(), "image_mode": bool(self.args.from_image),
                "authed": os.geteuid() == 0 or bool(self.session and self.session.alive()),
                "privacy": {"title": PRIVACY_TITLE, "points": PRIVACY_POINTS, "text": PRIVACY_TEXT}, "auth_text": AUTH_TEXT,
                "edit_privacy": EDIT_PRIVACY_NOTE, "idle_text": IDLE_TEXT, "idle_minutes": IDLE_MINUTES}

    def dispatch(self, name, data):
        """Run an API request here, or in the root session once there is one (the page, file
        choosers, notifications and the browser always stay with the user)."""
        if self.locked and name not in USER_SIDE:
            raise Fail("Administrator access was closed after {} minutes without activity. Choose Continue to carry on.".format(IDLE_MINUTES))
        if self.session and name not in USER_SIDE:
            if not self.session.alive():
                self.session = None
                raise Fail("The administrator session ended. Choose your drive again.")
            return self.session.call(name, data)
        fn = getattr(self, "api_" + name, None)
        if not fn:
            raise LookupError(name)
        return fn(data)

    def api_session(self, data):
        """Ask for the password once, and start the root session that reads the drive and builds.
        Root can read every file on SHARE (some are only readable by Batocera's own account), so
        the scan sees everything, and the copy keeps ownership and permissions as they are."""
        if os.geteuid() == 0 or (self.session and self.session.alive()):
            return {"ok": True}
        if self.editor and not self.editor.closed:
            self.editor.close()
        self.session = RootSession(self.args)
        try:
            self.session.start()
        except Fail:
            self.session = None
            raise
        self.last_active = time.time()
        return {"ok": True}

    def busy(self):
        """Building, checking or with an image open (here or in the root session)."""
        if self.building or (self.editor and not self.editor.closed):
            return True
        if self.session and self.session.alive():
            try:
                st = self.session.call("_status", {}, timeout=10)
                return bool(st.get("building") or st.get("editor"))
            except Fail:
                return False
        return False

    def api_install(self, data):
        cmds, note = install_plan(missing_tools())

        def job(update):
            if not cmds:
                raise Fail(note or "Nothing to install.")
            update(text="Waiting for your password...")
            if not run_install(cmds, gui=True):
                raise Fail("Installing failed or was cancelled. " + (note or ""))
            still = missing_tools()
            if still:
                raise Fail("Still missing after installing: " + ", ".join(still))
            return {"ok": True}
        return self.start_task("install", job)

    def api_launcher(self, data):
        return {"ok": True, "path": install_launcher()}

    # ---- source --------------------------------------------------------
    def api_drives(self, data):
        drives = [] if self.args.from_image else detect_drives()
        for d in drives:
            d["size_h"] = hs(d["size"])
        return {"drives": drives, "image": self.args.from_image, "mounted": mounted_partitions()}

    def scan_job(self, make_source):
        def job(update):
            self.mounts.cleanup()
            update(text="Opening SHARE...")
            src = make_source()
            ensure_share_dir(src, self.mounts)
            update(text="Scanning SHARE...", files=0)
            scan = scan_share(src.share_dir, lambda n: update(files=n))
            self.src, self.scan, self.cand = src, scan, None
            self.src_key = source_key(src)
            return {"label": src.label, "files": scan["seen"], "systems": systems_summary(scan), "remembered": load_choices(self.src_key),

                    "bezels": {d: sorted(scan["extras"][d]) for d in per_system(scan)}, "bezel_info": scan.get("bezel_info", []),
                    "batocera": scan.get("batocera"),
                    "user_bytes": scan["user_bytes"], "arcade_warning": ARCADE_WARNING}
        return self.start_task("scan", job)

    def api_use_drive(self, data):
        if self.args.from_image:
            return self.scan_job(lambda: source_from_image(self.args.from_image, self.mounts))
        disk = data.get("disk")
        d = next((x for x in detect_drives() if x["disk"] == disk), None)
        if not d:
            raise Fail("That drive isn't connected any more. Scan again.")
        return self.scan_job(lambda: source_from_drive(d))

    def api_use_paths(self, data):
        boot, share = data.get("boot", ""), data.get("share", "")
        return self.scan_job(lambda: source_from_paths(boot, share))

    def api_files_list(self, data):
        """One folder of SHARE for the Files step: what will be in the image, with the user's changes."""
        self.need_scan()
        selected, games = self.chosen(data)
        path = clean_rel(data.get("path") or "") or ""
        view = self.view(data, selected, games, always=True)
        base = PlanView(self.scan, self.src.share_dir, selected, games)
        items = view.listing(path)
        for it in items:  # what the earlier steps alone would do, so the page can tell what's a change
            if it.get("path"):
                it["planned"] = base.dir_state(it["path"]) if it["dir"] else ("in" if base.effective(it["path"], False) else "out")
        ch = view.changes()
        return {"path": path, "items": items, "summary": {
            "overrides": len(view.overrides), "adds": len(view.adds),
            "delta_h": ("+" if ch["delta_bytes"] >= 0 else "−") + hs(abs(ch["delta_bytes"])), "add_h": hs(ch["add_bytes"])}}

    def api_files_search(self, data):
        self.need_scan()
        selected, games = self.chosen(data)
        view = self.view(data, selected, games, always=True)
        base = PlanView(self.scan, self.src.share_dir, selected, games)
        items, more = view.search(data.get("q"))
        for it in items:
            it["planned"] = base.dir_state(it["path"]) if it["dir"] else ("in" if base.effective(it["path"], False) else "out")
        return {"items": items, "more": more}

    def api_forget_choices(self, data):
        if self.src_key:
            save_choices(self.src_key, {"forgotten": True})
        return {"ok": True}

    def api_paths_info(self, data):
        res = []
        for p_ in data.get("paths") or []:
            p_ = expand_path(p_)
            ok_ = bool(p_) and os.path.exists(p_)
            readable = ok_ and (os.geteuid() == 0 or os.access(p_, os.R_OK))
            res.append({"path": p_, "exists": ok_, "readable": readable,
                        "dir": ok_ and os.path.isdir(p_), "size_h": hs(tree_size(p_)[0]) if ok_ else ""})
        return {"paths": res}

    def api_pick_paths(self, data):
        """Native file/folder chooser: mode 'files' (several), 'folder', or 'image'."""
        mode, title = data.get("mode") or "files", data.get("title") or "Choose"
        start = expand_path(data.get("start") or "~")
        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", "--title=" + title, "--filename=" + start + "/"]
            if mode == "files":
                cmd += ["--multiple", "--separator=\n"]
            elif mode == "folder":
                cmd += ["--directory"]
            elif mode == "image":
                cmd += ["--file-filter=Disk images (*.img) | *.img", "--file-filter=All files | *"]
        elif shutil.which("kdialog"):
            if mode == "files":
                cmd = ["kdialog", "--getopenfilename", start, "--multiple", "--separate-output", "--title", title]
            elif mode == "folder":
                cmd = ["kdialog", "--getexistingdirectory", start, "--title", title]
            else:
                cmd = ["kdialog", "--getopenfilename", start, "*.img|Disk images", "--title", title]
        else:
            return {"unavailable": True}
        r_ = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        paths = [x for x in r_.stdout.strip().splitlines() if x.strip()]
        return {"paths": paths} if r_.returncode == 0 and paths else {"cancelled": True}

    # ---- editing an existing image -------------------------------------
    def api_find_images(self, data):
        return {"images": find_images()}

    def api_open_image(self, data):
        path = expand_path(data.get("path") or "")
        if not os.path.isfile(path):
            raise Fail("Image not found: " + (path or "(no file chosen)"))
        if self.editor and not self.editor.closed:
            raise Fail("Another image is already open. Close it first.")

        def job(update):
            if os.access(path, os.R_OK):
                update(text="Checking the image...")
                find_share_partition(path)  # a clear message before asking for a password
            update(text="Waiting for your password...")
            self.editor = EditorRun(path, gui=os.geteuid() != 0)
            info_ = self.editor.wait_ready()
            info_["storage"] = storage_of(path)
            home = os.statvfs(real_user().pw_dir)
            info_["home_free"] = home.f_bavail * home.f_frsize
            info_["home_free_h"] = hs(info_["home_free"])
            return info_
        return self.start_task("open_image", job)

    def need_editor(self):
        if not self.editor or self.editor.closed:
            raise Fail("No image is open.")
        return self.editor

    def api_edit_list(self, data):
        return self.need_editor().call("list", path=data.get("path") or "")

    def api_edit_delete(self, data):
        return self.need_editor().call("delete", paths=data.get("paths") or [])

    def api_edit_mkdir(self, data):
        return self.need_editor().call("mkdir", path=data.get("path") or "", name=(data.get("name") or "").strip())

    def edit_copy_job(self, kind, op, text="Copying...", **kw):
        ed = self.need_editor()

        def job(update):
            update(text=text)
            done = threading.Event()
            box = {}

            def work():
                try:
                    box["res"] = ed.call(op, **kw)
                except Fail as e:
                    box["err"] = str(e)
                done.set()
            threading.Thread(target=work, daemon=True).start()
            while not done.wait(0.3):
                if ed.progress:
                    update(progress=list(ed.progress), rate=ed.rate, files=ed.files)
                if ed.stage:
                    update(text=ed.stage)
            if "err" in box:
                raise Fail(box["err"])
            return box["res"]
        return self.start_task(kind, job)

    def api_edit_add(self, data):
        srcs = [expand_path(x) for x in data.get("srcs") or [] if x]
        for x in srcs:
            if not os.path.exists(x):
                raise Fail("Not found: " + x)
            if not os.access(x, os.R_OK):
                raise Fail("You don't have permission to read " + x)
        return self.edit_copy_job("edit_add", "add", srcs=srcs, dest=data.get("dest") or "")

    def api_edit_extract(self, data):
        dest = expand_path(data.get("dest") or "")
        return self.edit_copy_job("edit_extract", "extract", paths=data.get("paths") or [], dest=dest)

    def api_edit_search(self, data):
        return self.need_editor().call("search", q=data.get("q", ""))

    def api_backup_default(self, data):
        return {"path": default_backup_dir()}

    def api_edit_backup(self, data):
        dest = expand_path(data.get("dest") or default_backup_dir())
        return self.edit_copy_job("edit_backup", "backup", text="Getting ready to back up...", dest=dest)

    def api_sync_drives(self, data):
        """Batocera drives connected now, to sync an image's saves with."""
        res = []
        for d in detect_drives():
            res.append({"dev": d["share"], "label": "{} · {}{}".format(d["model"], hs(d["size"]), " · " + d["tran"] if d["tran"] else ""),
                        "detail": "{}, SHARE is {}{}".format(d["disk"], d["share"], " (mounted at {})".format(d["share_mount"]) if d.get("share_mount") else "")})
        return {"drives": res, "default_dest": default_backup_dir()}

    def sync_spec(self, data):
        d = data.get("drive") or {}
        if d.get("path"):
            return {"path": expand_path(d["path"])}
        if d.get("dev"):
            return {"dev": d["dev"]}
        raise Fail("Choose your Batocera drive first.")

    def api_edit_sync_preview(self, data):
        ed = self.need_editor()
        if not self.building:
            self.mounts.cleanup()  # a drive this app mounted read-only earlier would block writing to it
        return ed.call("sync_preview", drive=self.sync_spec(data))

    def api_edit_sync(self, data):
        spec = self.sync_spec(data)
        if not self.building:
            self.mounts.cleanup()
        return self.edit_copy_job("edit_sync", "sync", text="Getting ready to sync...", drive=spec,
                                  direction=data.get("direction"), backup=bool(data.get("backup")),
                                  dest=expand_path(data.get("dest") or default_backup_dir()))

    def api_edit_resize_info(self, data):
        return self.need_editor().call("resize_info")

    def api_edit_resize(self, data):
        try:
            free = int(float(data.get("free_gb")) * GIB)
        except (TypeError, ValueError):
            raise Fail("Enter the free space you want, in GB.")
        return self.edit_copy_job("edit_resize", "resize", text="Getting ready to resize...", free=free)

    def api_edit_cancel(self, data):
        if self.editor:
            self.editor.cancel()
        return {"ok": True}

    def api_close_image(self, data):
        ed = self.editor

        def job(update):
            if not ed or ed.closed:
                return {"fsck": None}
            update(text="Saving changes and checking the image...")
            res = ed.close()
            self.editor = None
            return res
        return self.start_task("close_image", job)

    def api_pick_folder(self, data):
        title = data.get("title") or "Choose a folder"
        start = expand_path(data.get("start") or "~")
        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", "--directory", "--title=" + title, "--filename=" + start + "/"]
        elif shutil.which("kdialog"):
            cmd = ["kdialog", "--getexistingdirectory", start, "--title", title]
        elif shutil.which("yad"):
            cmd = ["yad", "--file", "--directory", "--title=" + title, "--filename=" + start + "/"]
        else:
            return {"unavailable": True}
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        path = r.stdout.strip()
        return {"path": path} if r.returncode == 0 and path else {"cancelled": True}

    # ---- choices -------------------------------------------------------
    def need_scan(self):
        if not self.scan:
            raise Fail("Choose your Batocera drive first.")

    def api_candidates(self, data):
        self.need_scan()
        selected = [n for n in data.get("selected", []) if n in self.scan["roms"]]

        def job(update):
            update(text="Reading game lists...")
            cand = find_candidates(self.scan, self.src.share_dir, selected)
            self.cand = {g["key"]: g for g in cand["games"]}
            games = [{k: v for k, v in g.items() if k != "files"} for g in cand["games"]]
            arcade = sorted(set(g["system"] for g in games if g["system"].lower() in ARCADE), key=str.lower)
            return {"games": games, "warnings": cand["warnings"], "collections": cand["collections"],
                    "arcade": arcade, "arcade_warning": ARCADE_WARNING}
        return self.start_task("candidates", job)

    def api_titles(self, data):
        self.need_scan()
        system = data.get("system")
        if system not in self.scan["roms"]:
            raise Fail("Unknown system.")
        titles = system_titles(self.scan, self.src.share_dir, system)
        games = sorted(titles.values(), key=lambda g: g["name"].lower())
        return {"system": system, "arcade": system.lower() in ARCADE, "arcade_warning": ARCADE_WARNING,
                "games": [{k: g[k] for k in ("key", "name", "size", "bytes", "fav")} for g in games]}

    def chosen(self, data):
        self.need_scan()
        selected = [n for n in data.get("selected", []) if n in self.scan["roms"]]
        games = {}
        for k in data.get("games", []):  # favourites, collections, saves
            if self.cand and k in self.cand:
                games[k] = self.cand[k]
        for system, keys in (data.get("picks") or {}).items():  # games picked per system
            if system in self.scan["roms"] and system not in selected and keys:
                titles = system_titles(self.scan, self.src.share_dir, system)
                for k in keys:
                    if k in titles:
                        games.setdefault(k, titles[k])
        return selected, [g for g in games.values() if g["system"] not in selected]

    def api_destinations(self, data):
        return {"places": destinations(self.src), "default_name": "batocera.img"}

    def view(self, data, selected, games, always=False):
        """PlanView with the Files-step changes, or None when there are none."""
        ov, adds = data.get("overrides") or {}, data.get("adds") or []
        if not (ov or adds or always):
            return None
        return PlanView(self.scan, self.src.share_dir, selected, games, ov, adds)

    def api_size(self, data):
        """Running total for the pinned banner: the image size before save space is added."""
        selected, games = self.chosen(data)
        est = estimate(self.src, self.scan, selected, games, 0, self.view(data, selected, games))
        total = layout(self.src, est["data_bytes"], est["count"] + len(est["files"]), est["rec"])[0]
        return {"size_h": hs(est["size"]), "boot_h": hs(est["boot_bytes"]), "data_h": hs(est["data_bytes"]),
                "games_h": hs(est["games_bytes"]), "games": len(games), "rec": est["rec"], "total_h": hs(total)}

    def api_estimate(self, data):
        selected, games = self.chosen(data)
        spare = int(data.get("spare") or 0)
        res = {}
        try:
            dest = check_destination(os.path.join(data.get("folder") or "", data.get("name") or ""), self.src)
            res["dest"] = {k: dest[k] for k in ("path", "fstype", "exists", "free", "create", "folder")}
            res["dest"]["free_h"] = hs(dest["free"])
        except DriveMissing as e:
            res["dest_wait"] = str(e)
        except Fail as e:
            res["dest_error"] = str(e)
        est = estimate(self.src, self.scan, selected, games, max(spare, 1), self.view(data, selected, games))
        res.update({k: est[k] for k in ("rec", "heavy", "medium", "user_bytes", "rec_parts", "problems")})
        res["rows"] = [["BATOCERA partition (system)", hs(est["boot_bytes"])],
                       ["Games and data being copied", hs(est["data_bytes"])]]
        if games:
            res["rows"].append(["  of which favourites and saved games", hs(est["games_bytes"])])
        res["rows"].append(["Free space (saves, downloads, temporary files)", "{} GB".format(spare)])
        res["size"], res["size_h"] = est["size"], hs(est["size"])
        res["user_h"] = hs(est["user_bytes"])
        res["fits"] = False
        if "dest" in res:
            d, free, need = res["dest"], dest["free"], est["size"]
            old = dest["old_bytes"] if dest["exists"] else 0
            d["old_bytes"], d["old_h"], d["name"] = old, hs(old), os.path.basename(dest["path"])
            res["fits_keep"] = room_for(free, need)          # as a new file, nothing replaced
            res["fits_replace"] = room_for(free, need, old)  # replacing the existing image of the same name
            res["short_keep_h"] = hs(max(0, need + SPACE_MARGIN - free))
            res["short_replace_h"] = hs(max(0, need + SPACE_MARGIN - free - old))
            res["fits"] = res["fits_replace"] if dest["exists"] and data.get("overwrite") else res["fits_keep"]
            if dest["exists"]:
                res["replace_notes"] = replace_notes(d["name"], res["fits_keep"])
            st = storage_of(dest["folder"])
            removable = st["usb"] or bool(dest["ventoy"])
            res["write"] = {"removable": removable, "model": st["model"], "ventoy": bool(dest["ventoy"]),
                            "fstype": dest["fstype"]}
            if removable:
                res["write"]["local"] = local_room(est["boot_bytes"], est["data_bytes"], est["size"])
        view = self.view(data, selected, games, always=True)
        cols = collections_plan(self.src.share_dir, selected, view.files, view)
        res["collections"] = {"total": len(cols["summary"]), "dropped": len(cols["drop"]), "trimmed": len(cols["write"]),
                              "dropped_names": [c["name"] for c in cols["summary"] if c["rel"] in cols["drop"]]}
        return res

    # ---- build ---------------------------------------------------------
    def api_build(self, data):
        selected, games = self.chosen(data)
        spare = int(data.get("spare") or 0)
        if spare < 1:
            raise Fail("Choose at least 1 GB of free space.")
        dest = check_destination(os.path.join(data.get("folder") or "", data.get("name") or ""), self.src)
        if dest["create"]:
            makedirs_as_user(dest["folder"])
        if dest["exists"] and not data.get("overwrite"):
            raise Fail("{} already exists. Tick 'Replace it' or choose another name.".format(dest["path"]))
        view = self.view(data, selected, games)
        local = None
        if data.get("write") == "local" and (dest["ventoy"] or storage_of(dest["folder"])["usb"]):
            est0 = estimate(self.src, self.scan, selected, games, spare, view)
            room = local_room(est0["boot_bytes"], est0["data_bytes"], est0["size"])
            if not room["ok"]:
                raise Fail("Not enough space on this computer to build there first ({} needed, {} free). Choose "
                           "'Build directly on the drive' instead.".format(room["need_h"], room["free_h"]))
            makedirs_as_user(room["dir"])
            local = unique_path(os.path.join(room["dir"], os.path.basename(dest["path"])))
        plan = make_plan(self.src, self.scan, selected, games, local or dest["path"], spare, view)
        if local:
            plan["final"] = dest["path"]
        plan["verify"] = bool(data.get("verify"))
        ctx = report_context(self.src.label, self.scan, selected, games, plan, view)
        remember = data.get("remember") if isinstance(data.get("remember"), dict) else None
        old = dest["old_bytes"] if dest["exists"] else 0  # replaced, so its space is freed
        if not room_for(dest["free"], plan["size"], old):
            raise Fail("Not enough free space at {}: the image needs {}, and {} is free{}. Choose less free space or "
                       "another location, or free up space there.".format(dest["folder"], hs(plan["size"] + SPACE_MARGIN), hs(dest["free"]),
                                                  " (counting {} freed by replacing {})".format(
                                                      hs(old), os.path.basename(dest["path"])) if old else ""))

        def job(update):
            self.mounts.cleanup()
            update(text="Waiting for your password...", stage=None)
            self.building = True
            try:
                self.worker = WorkerRun(plan, gui=os.geteuid() != 0)
                result = None
                for ev in self.worker.events():
                    t = ev.get("t")
                    if t == "progress":
                        update(progress=[ev["done"], ev["total"], ev.get("pct", False)], rate=ev.get("rate"), files=ev.get("files"))
                    elif t == "stage":
                        update(stage=[ev["n"], ev["of"]], text=ev["text"], progress=None, rate=None, files=None)
                    elif t == "note":  # "clear": the progress shown belongs to the step before
                        update(text=ev["text"], **({"progress": None, "rate": None, "files": None} if ev.get("clear") else {}))
                    elif t == "info":
                        update(log={"level": ev.get("level", "ok"), "text": ev["text"]})
                    elif t == "done":
                        result = {"path": ev["path"], "size": hs(ev["size"]), "ventoy": bool(dest["ventoy"]),
                                  "folder": dest["folder"], "launcher": launcher_installed(), "splash_note": SPLASH_NOTE,
                                  "verify": ev.get("verify"), "report": build_report(ctx, ev), "local": bool(ev.get("local"))}
                        self.last_build = {"plan": dict(plan, output=ev["path"], final=None), "ctx": ctx, "raw": ev,
                                           "result": result}
                        if remember and self.src_key:
                            save_choices(self.src_key, dict(remember, image=ev["path"]))
                        self.pending_copy = None
                    elif t == "copy_failed":  # built here, but the copy to the drive didn't finish
                        self.pending_copy = {"plan": plan, "ctx": ctx, "raw": ev, "dest": dest, "remember": remember}
                        result = {"copy_failed": {k: ev.get(k) for k in ("local", "final", "text", "size_h", "cancelled")}}
                    elif t == "cancelled":
                        raise Fail("Cancelled. Your Batocera drive wasn't changed." +
                                   (" The unfinished image was removed." if ev.get("removed") else ""))
                    elif t == "error":
                        raise Fail(ev["text"] + (" (The unfinished image was removed.)" if ev.get("removed") else ""))
                if not result:
                    raise Fail("The build didn't finish.")
                return result
            finally:
                self.building = False
                self.worker = None
        return self.start_task("build", job)

    def api_local_builds(self, data):
        """Images built on this computer that are still waiting to be copied to their drive."""
        return {"builds": local_builds()}

    def api_delete_local(self, data):
        path = data.get("path") or ""
        if not in_local_builds(path):
            raise Fail("That isn't an image built on this computer.")
        remove_local_build(path)
        if self.pending_copy and self.pending_copy["raw"].get("local") == path:
            self.pending_copy = None
        return {"ok": True, "builds": local_builds()}

    def api_copy_local(self, data):
        """Copy an image built on this computer to its drive: again after a failed copy, or one left from
        an earlier session."""
        path = data.get("path") or ""
        if not in_local_builds(path):
            raise Fail("That isn't an image built on this computer.")
        pend = self.pending_copy if self.pending_copy and self.pending_copy["raw"].get("local") == path else None
        meta = next((b for b in local_builds() if b["path"] == path), {})
        final = (pend["raw"]["final"] if pend else meta.get("final")) or ""
        if not final:
            raise Fail("It isn't known where this image was meant to go, because it wasn't finished.")
        verify = bool(pend["plan"].get("verify")) if pend else bool(meta.get("verify"))
        u = real_user()

        def job(update):
            update(text="Waiting for your password...", stage=None)
            self.building = True
            try:
                self.worker = WorkerRun({"mode": "copy", "output": path, "final": final, "verify": verify,
                                         "owner": [u.pw_uid, u.pw_gid]}, gui=os.geteuid() != 0)
                for ev in self.worker.events():
                    t = ev.get("t")
                    if t == "progress":
                        update(progress=[ev["done"], ev["total"], ev.get("pct", False)], rate=ev.get("rate"), files=ev.get("files"))
                    elif t == "stage":
                        update(stage=[ev["n"], ev["of"]], text=ev["text"], progress=None, rate=None, files=None)
                    elif t == "note":  # "clear": the progress shown belongs to the step before
                        update(text=ev["text"], **({"progress": None, "rate": None, "files": None} if ev.get("clear") else {}))
                    elif t == "info":
                        update(log={"level": ev.get("level", "ok"), "text": ev["text"]})
                    elif t == "copy_failed":
                        return {"copy_failed": {k: ev.get(k) for k in ("local", "final", "text", "size_h", "cancelled")}}
                    elif t == "copied":
                        if not pend:
                            return {"copied": final, "size_h": hs(ev["size"])}
                        raw = dict(pend["raw"], path=final, local=True)
                        dest = pend["dest"]
                        result = {"path": final, "size": hs(ev["size"]), "ventoy": bool(dest["ventoy"]),
                                  "folder": dest["folder"], "launcher": launcher_installed(), "splash_note": SPLASH_NOTE,
                                  "verify": raw.get("verify"), "report": build_report(pend["ctx"], raw), "local": True}
                        self.last_build = {"plan": dict(pend["plan"], output=final, final=None), "ctx": pend["ctx"],
                                           "raw": raw, "result": result}
                        if pend.get("remember") and self.src_key:
                            save_choices(self.src_key, dict(pend["remember"], image=final))
                        self.pending_copy = None
                        return result
                    elif t == "cancelled":
                        raise Fail("Stopped. The image is still on this computer.")
                    elif t == "error":
                        raise Fail(ev["text"])
                raise Fail("The copy didn't finish.")
            finally:
                self.building = False
                self.worker = None
        return self.start_task("copy", job)

    def api_verify_image(self, data):
        """Check the image that was just built against the drive, when the copy check was left unticked."""
        lb = self.last_build
        if not lb:
            raise Fail("There's no image from this session to check.")

        def job(update):
            self.mounts.cleanup()
            update(text="Waiting for your password...", stage=None)
            self.building = True
            try:
                self.worker = WorkerRun(dict(lb["plan"], mode="verify"), gui=os.geteuid() != 0)
                checked = None
                for ev in self.worker.events():
                    t = ev.get("t")
                    if t == "progress":
                        update(progress=[ev["done"], ev["total"], ev.get("pct", False)], rate=ev.get("rate"), files=ev.get("files"))
                    elif t == "stage":
                        update(stage=[ev["n"], ev["of"]], text=ev["text"], progress=None, rate=None, files=None)
                    elif t == "verified":
                        checked = ev["verify"]
                    elif t == "cancelled":
                        raise Fail("Check stopped. The image wasn't changed.")
                    elif t == "error":
                        raise Fail(ev["text"])
                if checked is None:
                    raise Fail("The check didn't finish.")
                lb["raw"] = dict(lb["raw"], verify=checked)
                lb["result"] = dict(lb["result"], verify=checked, report=build_report(lb["ctx"], lb["raw"]))
                return lb["result"]
            finally:
                self.building = False
                self.worker = None
        return self.start_task("verify", job)

    def api_default_folder(self, data):
        return default_folder(self.src, data.get("remembered") or "")

    def api_drives_now(self, data):
        """Polled by the free-space step: places to save to (a Ventoy drive plugged in shows up)."""
        return {"places": destinations(self.src)}

    def api_cancel(self, data):
        if self.worker:
            self.worker.cancel()
        return {"ok": True}

    def api_open_folder(self, data):
        folder = data.get("path") or ""
        if os.path.isdir(folder) and shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True}

    def api_ping(self, data):
        self.last_ping = time.time()
        self.seen = True
        idle = data.get("idle")
        if isinstance(idle, (int, float)) and idle >= 0:  # milliseconds since the last click or key press
            self.last_active = max(self.last_active, time.time() - idle / 1000.0)
        return {"ok": True, "locked": bool(self.locked)}

    def api_quit(self, data):
        if self.building:
            raise Fail("The image is still being built.")
        if self.session and self.session.alive():
            st = self.session.call("_status", {}, timeout=10)
            if st.get("building"):
                raise Fail("The image is still being built or checked.")
        self.quit.set()
        return {"ok": True}

    def api__status(self, data):
        with self.lock:
            running = bool(self.task.get("running"))
        return {"building": self.building, "editor": bool(self.editor and not self.editor.closed),
                "running": running or self.building}

    def api__export(self, data):
        """What to keep when the session is closed for inactivity."""
        return {"last_build": self.last_build, "pending_copy": self.pending_copy,
                "image": self.editor.image if self.editor and not self.editor.closed else None}

    def api__import(self, data):
        self.last_build = data.get("last_build") or self.last_build
        self.pending_copy = data.get("pending_copy") or self.pending_copy
        return {"ok": True}

    # ---- closing administrator access after inactivity --------------------
    def running(self):
        """Something is running (a build, copy, check, sync or resize), here or in the session."""
        with self.lock:
            if self.building or self.task.get("running"):
                return True
        if self.session and self.session.alive():
            try:
                return bool(self.session.call("_status", {}, timeout=10).get("running"))
            except Fail:
                return False
        return False

    def check_idle(self):
        """Close administrator access after IDLE_LOCK seconds without a click or key press. Never while
        something is running; when it finishes, the time starts again from there."""
        has_root = (self.session and self.session.alive()) or (self.editor and not self.editor.closed)
        if self.locked or not has_root:
            return
        if self.running():
            self.last_active = time.time()
            return
        if time.time() - self.last_active < IDLE_LOCK:
            return
        state = {"had_session": False, "image": None}
        if self.session and self.session.alive():
            state["had_session"] = True
            try:
                self.kept = self.session.call("_export", {}, timeout=30) or {}
                state["image"] = self.kept.get("image")
            except Fail:
                self.kept = {}
            self.session.close()
            self.session = None
        if self.editor and not self.editor.closed:
            state["image"] = self.editor.image
            try:
                self.editor.close()
            except Fail:
                pass
        self.mounts.cleanup()
        self.locked = state

    def api_unlock(self, data):
        """Carry on after inactivity: the password again (for the build session), and what was kept."""
        st = self.locked
        if not st:
            return {"ok": True, "rescan": False, "image": None}
        if st["had_session"] and os.geteuid() != 0:
            self.session = RootSession(self.args)
            try:
                self.session.start()
            except Fail:
                self.session = None
                raise Fail("The password wasn't entered, so access is still closed. Choose Continue to try again.")
            self.session.call("_import", {k: self.kept.get(k) for k in ("last_build", "pending_copy")})
        self.locked = None
        self.last_active = time.time()
        return {"ok": True, "rescan": st["had_session"], "image": st.get("image")}


# API requests that always run in the user's own process, never in the root session
USER_SIDE = {"init", "install", "launcher", "pick_paths", "pick_folder", "open_folder", "ping", "quit",
             "find_images", "session", "unlock"}


class RootSession:
    """The browser version's root helper: one password prompt (pkexec), then it does all the work on
    the drive and the image (scan, Files step, build, checks), answering API requests over JSON lines.
    The page, the browser, file choosers and notifications stay with the user."""

    def __init__(self, args):
        self.args = args
        self.proc = None
        self.lock = threading.Lock()
        self.pending = {}
        self.next_id = 0
        self.dead = False

    def start(self):
        prefix = elevate_prefix(gui=True)
        if prefix is None:
            raise Fail("No way to ask for your password was found (pkexec isn't installed). Use the text version: "
                       "python3 batocera_to_img.py --terminal")
        u = real_user()
        self.proc = subprocess.Popen(prefix + [sys.executable, SCRIPT, "--session"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            self.proc.stdin.write((json.dumps({"uid": u.pw_uid, "gid": u.pw_gid,
                                               "from_image": getattr(self.args, "from_image", None)}) + "\n").encode())
            self.proc.stdin.flush()
        except OSError:  # the password prompt was cancelled before it started
            pass
        line = self.proc.stdout.readline()
        try:
            ready = json.loads(line) if line else {}
        except ValueError:
            ready = {}
        if ready.get("t") != "ready":
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.wait()
            self.dead = True
            raise Fail("The password wasn't entered, so your drive wasn't opened. Choose it again to retry.")
        threading.Thread(target=self.reader, daemon=True).start()

    def reader(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            slot = self.pending.get(msg.get("id"))
            if slot:
                slot[1] = msg
                slot[0].set()
        self.dead = True
        for ev, _ in list(self.pending.values()):
            ev.set()

    def alive(self):
        return bool(self.proc) and not self.dead and self.proc.poll() is None

    def call(self, name, data, timeout=None):
        if not self.alive():
            raise Fail("The administrator session ended. Choose your drive again.")
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            slot = [threading.Event(), None]
            self.pending[rid] = slot
            try:
                self.proc.stdin.write((json.dumps({"id": rid, "name": name, "data": data}) + "\n").encode())
                self.proc.stdin.flush()
            except (OSError, ValueError):
                self.pending.pop(rid, None)
                raise Fail("The administrator session ended. Choose your drive again.")
        try:
            if not slot[0].wait(timeout):
                raise Fail("The administrator session didn't answer.")
        finally:
            self.pending.pop(rid, None)
        msg = slot[1]
        if not msg:
            raise Fail("The administrator session ended. Choose your drive again.")
        if msg.get("lookup"):
            raise LookupError(name)
        return msg.get("result")

    def close(self):
        if self.alive():
            try:
                self.call("_quit", {}, timeout=60)
            except Fail:
                pass
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                stop_group(self.proc)


def session_main():
    """The root session (see RootSession): a WebApp running as root, answering requests on stdin."""
    try:
        init = json.loads(sys.stdin.readline() or "{}")
    except ValueError:
        return 2
    if os.geteuid() != 0:
        return 2
    if init.get("uid") is not None and "PKEXEC_UID" not in os.environ and "SUDO_USER" not in os.environ:
        os.environ["PKEXEC_UID"] = str(init["uid"])  # so real_user() still means the person
    app = WebApp(argparse.Namespace(from_image=init.get("from_image"), no_browser=True, port=0, allow_root_gui=True))
    out_lock = threading.Lock()

    def send(obj):
        with out_lock:
            sys.stdout.write(json.dumps(obj) + "\n")
            sys.stdout.flush()

    def shutdown():
        if app.worker:
            app.worker.cancel()
            for _ in range(240):
                if not app.building:
                    break
                time.sleep(0.5)
        if app.editor and not app.editor.closed:
            try:
                app.editor.close()
            except Fail:
                pass
        app.mounts.cleanup()

    def handle(msg):
        name, rid = msg.get("name") or "", msg.get("id")
        if name == "_quit":
            shutdown()
            send({"id": rid, "result": {"ok": True}})
            os._exit(0)
        fn = getattr(app, "api_" + name, None) if re.match(r"^\w+$", name) else None
        if not fn:
            return send({"id": rid, "lookup": True})
        try:
            res = fn(msg.get("data") or {})
        except Fail as e:
            res = {"error": str(e)}
        except Exception as e:
            res = {"error": "Unexpected error: {!r}".format(e)}
        send({"id": rid, "result": res})

    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C in the user's terminal is handled by the front end
    send({"t": "ready"})
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        threading.Thread(target=handle, args=(msg,), daemon=True).start()
    shutdown()  # the front end went away
    return 0


class _Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.split("?")[0] == "/" and ("t=" + app.token) in self.path:
                self.send(200, PAGE.replace("__TOKEN__", app.token), "text/html; charset=utf-8")
            elif self.path == "/favicon.ico":
                self.send(204, b"", "image/x-icon")
            else:
                self.send(403, "Open the link the program printed or opened for you.", "text/plain")

        def do_POST(self):
            name = self.path.split("/api/", 1)[-1]
            if self.headers.get("X-Token") != app.token or not re.match(r"^\w+$", name):
                return self.send(403, '{"error":"forbidden"}', "application/json")
            if name.startswith("_"):
                return self.send(404, '{"error":"unknown"}', "application/json")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(length) or b"{}") if length else {}
                app.last_ping = time.time()
                res = app.dispatch(name, data)
            except LookupError:
                return self.send(404, '{"error":"unknown"}', "application/json")
            except Fail as e:
                res = {"error": str(e)}
            except Exception as e:
                res = {"error": "Unexpected error: {!r}".format(e)}
            self.send(200, json.dumps(res), "application/json")
    return Handler


def open_browser(url):
    """Open the page in the user's browser (as the user, never as root)."""
    env = dict(os.environ)
    if os.geteuid() == 0:
        return False
    for cmd in (["xdg-open", url], ["gio", "open", url], ["sensible-browser", url]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                 start_new_session=True)
                return True
            except OSError:
                continue
    try:
        import webbrowser
        return webbrowser.open(url)
    except Exception:
        return False


def gui_main(args):
    app = WebApp(args)
    server = _Server(("127.0.0.1", args.port or 0), make_handler(app))
    url = "http://127.0.0.1:{}/?t={}".format(server.server_address[1], app.token)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opened = False if args.no_browser else open_browser(url)
    tty = sys.stdout.isatty()
    if tty or args.no_browser:
        print()
        print("  {}".format(APP))
        print("  " + ("Opened in your web browser." if opened else "Open this link in your web browser:"))
        print("  " + url)
        print("  Leave this window open while you use it. Press Ctrl+C to quit.")
        print("  (For the text-only version, start it with --terminal.)")
        sys.stdout.flush()
    elif not opened:
        if launch_in_terminal():
            server.shutdown()
            return 0
    try:
        tick = 0
        while not app.quit.is_set():
            time.sleep(1)
            tick += 1
            if tick % 5 == 0:
                app.check_idle()
            idle = time.time() - app.last_ping
            if idle > (180 if app.seen else 900) and not (idle < 1800 and app.busy()) and not app.building:
                break  # the browser tab was closed
    except KeyboardInterrupt:
        if app.worker:
            app.worker.cancel()
            while app.building:
                time.sleep(0.5)
    if app.session:
        app.session.close()  # cancels anything still running there and releases what it mounted
    if app.editor and not app.editor.closed:
        try:
            app.editor.close()
        except Fail:
            pass
    app.mounts.cleanup()
    server.shutdown()
    return 0


def launch_in_terminal():
    """Fallback when no browser can be opened: run the text version in a terminal window."""
    cmd = [sys.executable, SCRIPT, "--terminal"]
    for term, flag in (("x-terminal-emulator", "-e"), ("kgx", "--"), ("gnome-terminal", "--"), ("konsole", "-e"),
                       ("xfce4-terminal", "-x"), ("mate-terminal", "-x"), ("tilix", "-e"), ("alacritty", "-e"),
                       ("kitty", ""), ("foot", ""), ("xterm", "-e"), ("ptyxis", "--")):
        if shutil.which(term):
            subprocess.Popen([term] + ([flag] if flag else []) + cmd, start_new_session=True)
            return True
    return False


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Batocera to Ventoy</title>
<style>
:root{--bg:#0f1220;--panel:#171b2e;--panel2:#1e2340;--line:#2b3157;--text:#e8eaf6;--muted:#9aa0c3;
--accent:#ff7a2f;--accent2:#ffb36b;--ok:#3ecf8e;--warn:#f5c04a;--bad:#ff5d6c;--blue:#6c8cff;--r:14px}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Ubuntu,Cantarell,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:14px;padding:16px 28px;border-bottom:1px solid var(--line);background:#121630;position:sticky;top:0;z-index:5}
.logo{width:38px;height:38px;border-radius:10px;background:linear-gradient(135deg,var(--accent),#ff4f7b);display:grid;place-items:center;font-weight:800;color:#fff;font-size:18px}
header h1{font-size:17px;margin:0}header small{color:var(--muted)}
.steps{display:flex;gap:6px;margin-left:auto;flex-wrap:wrap}
.steps span{font-size:12px;padding:4px 10px;border-radius:99px;background:var(--panel);color:var(--muted);border:1px solid var(--line)}
.steps span.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.steps span.done{color:var(--ok);border-color:#2a5d4a}
main{max-width:980px;margin:0 auto;padding:28px 24px 120px}
section{display:none}section.show{display:block;animation:fade .25s ease}
@keyframes fade{from{opacity:0;transform:translateY(6px)}to{opacity:1}}
h2{font-size:26px;margin:0 0 6px}h3{margin:0 0 8px;font-size:17px}
p.lead{color:var(--muted);margin:0 0 22px;font-size:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:20px 22px;margin:0 0 16px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:760px){.grid2{grid-template-columns:1fr}.steps{display:none}}
.btn{appearance:none;border:1px solid var(--line);background:var(--panel2);color:var(--text);padding:10px 18px;border-radius:10px;font:inherit;font-weight:600;cursor:pointer;transition:.15s}
.btn:hover{border-color:var(--accent2)}.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}.btn.primary:hover{filter:brightness(1.08)}
.btn.small{padding:6px 12px;font-size:13px}.chk.off{opacity:.55}.btn.danger{border-color:#6b2a33;color:#ff9aa4}
.bar-actions{position:fixed;left:0;right:0;bottom:0;background:rgba(15,18,32,.92);backdrop-filter:blur(8px);border-top:1px solid var(--line);padding:14px 24px;display:flex;justify-content:center}
.bar-actions .inner{max-width:980px;width:100%;display:flex;gap:10px;align-items:center}
.bar-actions .spacer{flex:1}.bar-actions .summary{color:var(--muted);font-size:14px}
ul.ticks{list-style:none;padding:0;margin:0}ul.ticks li{padding:4px 0 4px 28px;position:relative}
ul.ticks li:before{content:"✔";position:absolute;left:4px;color:var(--ok);font-weight:700}
ul.ticks li.bad:before{content:"✖";color:var(--bad)}ul.ticks li.warn:before{content:"⚠";color:var(--warn)}
.how{counter-reset:n;display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}
.how div{background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:14px;font-size:14px;color:var(--muted)}
.how div b{display:block;color:var(--text);margin-bottom:4px}
.how div:before{counter-increment:n;content:counter(n);display:inline-grid;place-items:center;width:24px;height:24px;border-radius:50%;background:var(--accent);color:#fff;font-weight:700;font-size:13px;margin-bottom:8px}
@media(max-width:760px){.how{grid-template-columns:1fr 1fr}}
.drive{display:flex;gap:16px;align-items:center;border:2px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:10px;cursor:pointer;background:var(--panel2)}
.drive.sel{border-color:var(--accent)}.drive .icon{font-size:30px}.drive .meta{color:var(--muted);font-size:13px}
.seg{display:inline-flex;background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:4px;gap:4px;flex-wrap:wrap}
.seg button{border:0;background:transparent;color:var(--muted);padding:9px 14px;border-radius:9px;font:inherit;font-weight:600;cursor:pointer}
.seg button.on{background:var(--accent);color:#fff}
.tools{display:flex;gap:10px;align-items:center;margin:14px 0;flex-wrap:wrap}
input[type=text],input[type=number]{background:#0d1022;border:1px solid var(--line);color:var(--text);border-radius:10px;padding:10px 12px;font:inherit;width:100%}
input:focus{outline:2px solid var(--accent);border-color:transparent}
.search{max-width:280px}
.sysgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:8px}
.sys{display:flex;flex-direction:column;gap:4px;padding:9px 12px 7px;border-radius:10px;background:var(--panel2);border:1px solid var(--line);user-select:none}
.sys .main{display:flex;align-items:center;gap:10px;cursor:pointer}
.sys.on{border-color:var(--ok);background:#163028}.sys.part{border-color:var(--warn);background:#2a2614}
.pickbtn{align-self:flex-start;background:none;border:0;color:var(--accent2);font:inherit;font-size:12px;font-weight:600;padding:2px 0 0 27px;cursor:pointer}
.pickbtn:hover{text-decoration:underline}
.modal{position:fixed;inset:0;background:rgba(5,7,15,.78);z-index:30;display:flex;align-items:flex-start;justify-content:center;padding:36px 16px}
.modal[hidden]{display:none}
.arcflag{position:relative;cursor:help;outline:none}
.arcflag .tip{display:none;position:absolute;z-index:60;left:0;top:calc(100% + 6px);width:min(440px,78vw);padding:10px 12px;border-radius:10px;
  background:#2c2614;border:1px solid #5e4a1d;color:#ffdf9a;font-size:12.5px;font-weight:400;line-height:1.45;white-space:normal;text-align:left;box-shadow:0 8px 24px rgba(0,0,0,.45)}
.arcflag .tip b{display:block;margin-bottom:4px}
.arcflag:hover .tip,.arcflag:focus-visible .tip,.arcflag.show .tip{display:block}
.subpanel{margin-top:14px;border-top:1px solid var(--line);padding-top:14px}.subpanel[hidden]{display:none}
.shead{display:flex;align-items:center;gap:10px;margin:0 0 8px;font-size:13px;color:var(--muted)}
.xtable .where{font-size:12px;color:var(--muted)}
.shead a{color:var(--accent);cursor:pointer;text-decoration:underline}
.sytable{width:100%;border-collapse:collapse;font-size:13px}.sytable td{padding:5px 6px;border-top:1px solid var(--line)}
.radios{display:flex;flex-direction:column;gap:6px;margin:10px 0}.radios label{display:flex;gap:8px;align-items:center;cursor:pointer}
.dialog{background:var(--panel);border:1px solid var(--line);border-radius:16px;max-width:860px;width:100%;max-height:calc(100vh - 72px);display:flex;flex-direction:column;padding:18px 20px;box-shadow:0 20px 60px rgba(0,0,0,.6)}
.dhead{display:flex;align-items:center;gap:12px}.dhead h3{flex:1;margin:0;font-size:19px}
.pklist{overflow:auto;flex:1;min-height:160px;border-top:1px solid var(--line);margin-top:6px;padding-top:6px}
.sys input{accent-color:var(--ok);width:17px;height:17px;flex:none}.sys .nm{flex:1;min-width:70px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sys .sz{flex:0 1 auto;min-width:0}
.sys .sz{font-size:12px;color:var(--muted);text-align:right;line-height:1.2}
.muted{color:var(--muted)}.small{font-size:13px}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;background:var(--panel2);border:1px solid var(--line);color:var(--muted)}
.pill.fav{color:var(--warn);border-color:#5e4a1d}.pill.sv{color:var(--blue);border-color:#2c3a74}
.switch{display:flex;align-items:center;gap:12px;cursor:pointer}
.switch input{appearance:none;width:44px;height:24px;border-radius:99px;background:#39406b;position:relative;cursor:pointer;transition:.2s;flex:none}
.switch input:after{content:"";position:absolute;top:3px;left:3px;width:18px;height:18px;border-radius:50%;background:#fff;transition:.2s}
.switch input:checked{background:var(--ok)}.switch input:checked:after{left:23px}
.switch input:indeterminate{background:#8a6d1f}.switch input:indeterminate:after{left:13px}
details{border:1px solid var(--line);border-radius:10px;margin:8px 0;background:var(--panel2)}
summary{padding:10px 14px;cursor:pointer;font-weight:600}
.issues{list-style:none;margin:0;padding:0 14px 12px}.issues li{margin:8px 0;line-height:1.4}
.issues .lv{display:inline-block;width:1.4em}.issues .stg{color:var(--muted);font-size:12px}
.issues pre{white-space:pre-wrap;word-break:break-all;font-size:12px;color:var(--muted);margin:4px 0 0 1.4em}
.rsec{padding:0 14px 12px}.rsec h4{margin:14px 0 4px;font-size:14px}.rsec ul{margin:0;padding-left:20px}
.rsec li{margin:2px 0;word-break:break-word}
.notice .acts{margin-top:10px;display:flex;gap:8px;flex-wrap:wrap}
.games{padding:4px 14px 12px}.game{display:flex;gap:10px;align-items:center;padding:4px 0;font-size:14px}
.game input{accent-color:var(--ok)}.game.locked{opacity:.7}.game.locked input{cursor:not-allowed}.game .gn{flex:1}
.place{display:flex;gap:12px;align-items:center;padding:12px 14px;border:2px solid var(--line);border-radius:12px;margin-bottom:8px;cursor:pointer;background:var(--panel2)}
.place.sel{border-color:var(--accent)}.place .grow{flex:1}
table.break{width:100%;border-collapse:collapse}table.break td{padding:7px 0;border-bottom:1px solid var(--line)}
table.break td:last-child{text-align:right;font-weight:600}table.break tr.total td{font-size:18px;color:var(--accent2);border-bottom:0}
.rec{display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.rec input{width:110px;font-size:20px;font-weight:700;text-align:center}
.notice{border-radius:12px;padding:12px 16px;margin:12px 0;border:1px solid}
.notice.warn{background:#2c2614;border-color:#5e4a1d;color:#ffdf9a}.notice.bad{background:#2f1519;border-color:#6b2a33;color:#ffb3bb}
.notice.ok{background:#12291f;border-color:#2a5d4a;color:#a6f0cb}.notice.info{background:#151d3d;border-color:#2c3a74;color:#c3ceff}
.progress{height:14px;background:#0d1022;border-radius:99px;overflow:hidden;border:1px solid var(--line)}
.progress div{height:100%;width:0;background:linear-gradient(90deg,var(--accent),#ff4f7b);transition:width .3s}
.progress.indet div{width:30%;animation:slide 1.2s infinite ease-in-out}
@keyframes slide{0%{margin-left:-30%}100%{margin-left:100%}}
.stagelist{list-style:none;padding:0;margin:14px 0}.stagelist li{padding:6px 0 6px 30px;position:relative;color:var(--muted)}
.stagelist li:before{content:"○";position:absolute;left:6px}.stagelist li.on{color:var(--text);font-weight:600}
.stagelist li.on:before{content:"◉";color:var(--accent)}.stagelist li.done{color:var(--ok)}.stagelist li.done:before{content:"✔"}
.log{font-size:13px;color:var(--muted);max-height:160px;overflow:auto}
.big{font-size:44px;line-height:1}.center{text-align:center}
code{background:#0d1022;border:1px solid var(--line);border-radius:6px;padding:1px 6px;font-size:13px}
.toast{position:fixed;top:80px;left:50%;transform:translateX(-50%);z-index:20;max-width:720px;width:calc(100% - 40px)}
.spin{display:inline-block;width:16px;height:16px;border:2px solid var(--muted);border-top-color:var(--accent);border-radius:50%;animation:sp 1s linear infinite;vertical-align:-3px;margin-right:8px}
@keyframes sp{to{transform:rotate(360deg)}}
.pins{position:sticky;z-index:4;display:flex;flex-direction:column;gap:8px;margin:-8px -6px 8px;padding:8px 6px 10px;background:var(--bg)}
.pins:empty,.pins.none{display:none}
html{overflow-anchor:none}  /* the page keeps itself still (see steady()), the same in every browser */
.pin-size{display:flex;gap:2px 14px;align-items:center;flex-wrap:wrap;background:#151d3d;border:1px solid #2c3a74;color:#c3ceff;border-radius:12px;padding:10px 16px;box-shadow:0 8px 24px rgba(0,0,0,.45)}
.pin-size b{color:#fff;font-size:17px}.pin-size .free{color:var(--accent2);font-weight:700;font-size:16px}.pin-size .grow{flex:1}
.pinned-warn{margin:0}
.pinned-warn .notice{margin:0;box-shadow:0 8px 24px rgba(0,0,0,.45);background:#2c2614}
.pinned-warn details{border:0;background:transparent;margin:0}
.pinned-warn summary{padding:0;list-style:none;display:flex;gap:10px;align-items:center;cursor:pointer}
.pinned-warn summary::-webkit-details-marker{display:none}
.pinned-warn summary .tog{margin-left:auto;font-size:12px;font-weight:600;color:#ffdf9a;opacity:.8;white-space:nowrap}
.pinned-warn details[open] summary .tog:after{content:"Hide details"}.pinned-warn details:not([open]) summary .tog:after{content:"Why?"}
.pinned-warn .why{display:block;margin-top:8px}
.xbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}.xbar .spacer{flex:1}
.crumbs{display:flex;gap:4px;align-items:center;flex-wrap:wrap;font-size:14px}
.crumbs a{color:var(--accent2);cursor:pointer;text-decoration:none;font-weight:600}.crumbs a:hover{text-decoration:underline}
.crumbs span.sep{color:var(--muted)}
.xcard{padding:6px 10px}
.xtable{width:100%;border-collapse:collapse;font-size:14px}
.xtable.busy{opacity:.55;pointer-events:none;transition:opacity .15s .15s}
.xtable td{padding:7px 6px;border-bottom:1px solid var(--line);vertical-align:middle}
.xtable tr:last-child td{border-bottom:0}.xtable tr:hover td{background:#1b2040}
.xtable td.c{width:28px}.xtable td.r{text-align:right;white-space:nowrap;color:var(--muted)}
.xtable td.nm{word-break:break-word}.xtable td.nm a{color:var(--text);cursor:pointer;font-weight:600}.xtable td.nm a:hover{color:var(--accent2)}
.xtable input{accent-color:var(--ok);width:16px;height:16px}
.xtable tr.out td.nm,.xtable tr.out td.r,.xtable tr.empty td.nm,.xtable tr.empty td.r{opacity:.5}
.st{font-size:12px;white-space:nowrap;width:90px}.st.in{color:var(--ok)}.st.out{color:var(--bad)}.st.partial{color:var(--warn)}.st.empty{color:var(--muted)}
input[type=checkbox]:indeterminate{accent-color:var(--warn)}
.xtable tr.edited td.c{box-shadow:inset 3px 0 0 var(--warn)}
.xtable tr.partial td.nm>a,.xtable tr.edited td.nm>a{color:var(--warn)}
.pill.chg{color:var(--warn);border-color:#5e4a1d;background:#2a2614}.pill.pk{color:#c49bff;border-color:#4b3a74}
.legend .sw{display:inline-block;width:3px;height:14px;background:var(--warn);vertical-align:-2px;margin-right:4px}
.xtype{display:flex;gap:8px;margin:6px 0}
.spacebar{height:16px;border-radius:99px;background:#0d1022;border:1px solid var(--line);overflow:hidden}
.spacebar div{height:100%;background:linear-gradient(90deg,var(--ok),var(--warn));width:0}
.choice{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:18px 0}
.choice .card{display:flex;flex-direction:column;gap:8px}.choice .card p{flex:1;margin:0}
@media(max-width:760px){.choice{grid-template-columns:1fr}}
.off{opacity:.4;pointer-events:none;filter:grayscale(1)}
label.chk{display:flex;gap:10px;align-items:flex-start;cursor:pointer}label.chk input{margin-top:4px;accent-color:var(--accent)}
</style>
</head>
<body>
<header>
  <div class="logo">B</div>
  <div><h1>Batocera to Ventoy</h1><small id="ver"></small></div>
  <nav class="steps" id="steps"></nav>
</header>
<div class="toast" id="toast"></div>
<div class="modal" id="askModal" hidden><div class="dialog" role="alertdialog" aria-modal="true" aria-labelledby="askTitle" style="max-width:600px">
  <div class="dhead"><h3 id="askTitle"></h3></div><div id="askBody" style="margin-top:10px"></div>
  <div id="askBtns" style="display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;margin-top:18px"></div></div></div>
<div class="modal" id="picker" hidden><div class="dialog" role="dialog" aria-modal="true" aria-labelledby="pkTitle">
  <div class="dhead"><h3 id="pkTitle"></h3><button class="btn primary small" id="pkDone">Done</button></div>
  <p class="muted small" style="margin:6px 0">Tick the games you want from this system. Each game comes with all its discs, its artwork and its bezel, and the system gets a trimmed game list with just these games.</p>
  <div class="notice info small" style="margin:6px 0">🖼 <b>Artwork:</b> each game's images, videos and manuals are found from the system's <code>gamelist.xml</code>, in whatever folders it points to, plus files named after the game (such as <code>Game-image.png</code>). Anything else you want from this system can be ticked or added on the <b>Files</b> step.</div>
  <div id="pkArc"></div>
  <div class="tools" style="margin:8px 0"><input type="text" class="search" id="pkSearch" placeholder="Search games…">
    <button class="btn small" id="pkAll">Tick all shown</button><button class="btn small" id="pkNone">Untick all shown</button>
    <button class="btn small" id="pkWhole">Include the whole system</button></div>
  <p class="small" id="pkCount" style="margin:0"></p>
  <div class="pklist" id="pkList"></div>
  <div class="center" style="padding-top:8px"><button class="btn small" id="pkMore" hidden>Show more</button></div>
</div></div>
<main>
<div class="pins none" id="pins">
  <div id="sizePin" class="pin-size" hidden></div>
  <div id="arcadeWarn" class="pinned-warn" hidden><div class="notice warn"><details id="arcDetails"><summary><b>⚠ <span id="arcLabel">Arcade games selected</span> (<span id="arcSys"></span>): check they start</b><span class="tog"></span></summary><span class="small why" id="arcWhy"></span></details></div></div>
</div>

<section id="welcome">
  <h2>Put Batocera on your Ventoy drive</h2>
  <p class="lead">This turns your Batocera USB drive into a single bootable <b>.img</b> file. Copy it onto a
  <b>Ventoy</b> multiboot drive and Batocera shows up in Ventoy's menu next to everything else you boot.</p>
  <div class="how">
    <div><b>Find your drive</b>Plug in your Batocera USB drive.</div>
    <div><b>Choose systems</b>Keep the image small by picking only what you play.</div>
    <div><b>Keep favourites</b>Bring along favourites, collections and games with saves.</div>
    <div><b>Build</b>Get one .img file, ready for Ventoy.</div>
  </div>
  <div id="leftovers"></div>
  <div class="choice">
    <div class="card"><h3>🧱 Build a new image</h3><p class="muted">From your Batocera USB drive, choosing the systems and games to include.</p>
      <button class="btn primary" id="buildStart">Build a new image</button></div>
    <div class="card"><h3>✏️ Edit an existing image</h3><p class="muted">Add more games, back up or pull out your saves, sync saves with your Batocera drive, or resize an image you built before.</p>
      <button class="btn" id="editStart">Edit an existing image</button></div>
  </div>
  <div class="grid2">
    <div class="card"><h3>What you get</h3><ul class="ticks">
      <li>Your saves, settings and favourites, kept inside the image between boots</li>
      <li>Room for new saves that you choose</li>
      <li>Only the systems you want, so it fits your drive</li></ul></div>
    <div class="card"><h3>Safe by design</h3><ul class="ticks">
      <li>Your Batocera drive is only read, never changed</li>
      <li>You review everything before anything is written</li>
      <li>You can cancel at any time</li></ul></div>
  </div>
  <div id="launcherCard" class="card" hidden>
    <h3>Start it with one click next time</h3>
    <p class="muted small">Add "Batocera to Ventoy" to your app menu so you don't need to find this file again.</p>
    <button class="btn small" id="launcherBtn">Add to app menu</button>
  </div>
</section>

<section id="check">
  <h2>Checking your system</h2>
  <p class="lead">A few standard Linux tools are needed to read the drive and build the image.</p>
  <div class="card"><ul class="ticks" id="checkList"></ul></div>
  <div id="installBox"></div>
</section>

<section id="drive">
  <h2>Choose your Batocera drive</h2>
  <p class="lead">Looking for a drive with partitions named <code>BATOCERA</code> and <code>SHARE</code>.</p>
  <div id="driveList"></div>
  <div id="driveNone" class="card" hidden>
    <h3>No Batocera drive found</h3>
    <p class="muted">Plug it in and scan again, or point to the BATOCERA and SHARE locations yourself.</p>
    <div class="tools"><button class="btn" id="rescanBtn">Scan again</button>
      <button class="btn" id="manualBtn">Choose locations myself</button>
      <button class="btn danger" id="exitBtn">Exit</button></div>
  </div>
  <div id="manualBox" class="card" hidden>
    <h3>Choose the locations</h3>
    <p class="muted small">BATOCERA must be the mounted system partition of a drive. SHARE is the folder that contains <code>roms</code>.</p>
    <p><b>BATOCERA</b></p><div class="tools"><input type="text" id="bootPath" placeholder="/run/media/you/BATOCERA"><button class="btn small" data-browse="bootPath">Browse…</button></div>
    <p><b>SHARE</b></p><div class="tools"><input type="text" id="sharePath" placeholder="/run/media/you/SHARE"><button class="btn small" data-browse="sharePath">Browse…</button></div>
    <p class="muted small">Mounted partitions (click to use):</p><div id="mountedList" class="tools"></div>
  </div>
  <div id="scanBox" class="card" hidden><span class="spin"></span><span id="scanText">Scanning…</span></div>
</section>

<section id="systems">
  <h2>Choose game systems</h2>
  <p class="lead">Everything outside the roms folder (saves, BIOS files, settings) is always copied. Custom bezels are only copied for included systems.</p>
  <p class="muted small">An included system's whole folder is copied. If its <code>gamelist.xml</code> points to artwork, videos or manuals kept outside that folder, just those files come along too.</p>
  <p class="muted small" id="bezelNote"></p>
  <div id="rememberBox"></div>
  <div class="notice info"><b>Only want a few games from a system?</b> Leave the system unticked here. The next step lets you add just your favourites, games from your collections and games you have saves for, from any system you leave out.</div>
  <p class="muted small">Every system with games starts ticked. Untick the ones you don't want, or use Select none and tick the ones you do.</p>
  <div class="tools">
    <input type="text" class="search" id="sysSearch" placeholder="Search systems…">
    <button class="btn small" id="allBtn">Select all</button><button class="btn small" id="noneBtn">Select none</button>
    <span class="muted small" id="emptyNote"></span>
  </div>
  <div class="sysgrid" id="sysGrid"></div>
</section>

<section id="extras">
  <h2>Favourites, collections and saved games</h2>
  <p class="lead">Your favourite games, games in your collections and games you have saves for. Ones already included on the Systems step show ticked; tick more to bring them along from systems you left out. They're copied with their artwork, and those systems get a trimmed game list containing just the games you add.</p>
  <div class="notice info small" style="margin:0 0 12px">🖼 <b>Artwork:</b> each game's images, videos and manuals are found from the system's <code>gamelist.xml</code>, in whatever folders it points to, plus files named after the game (such as <code>Game-image.png</code>). Anything else you want from those systems can be ticked or added on the <b>Files</b> step.</div>
  <div id="extrasBody"></div>
</section>

<section id="files">
  <h2>Check the files</h2>
  <p class="lead">Everything on your SHARE partition, and whether it will go into the image. Untick anything to leave it out, tick anything to bring it in, or add files from your computer. Changes here override the earlier steps.</p>
  <div class="xbar"><div class="crumbs" id="fCrumbs"></div><span class="spacer"></span>
    <button class="btn small" id="fAddFiles">Add files…</button><button class="btn small" id="fAddFolder">Add folder…</button>
    <button class="btn small" id="fUndo">Undo all changes</button></div>
  <div class="xtype" id="fType" hidden><input type="text" id="fTypePath" placeholder="No file chooser available: type the full path of a file or folder on your computer"><button class="btn small" id="fTypeAdd">Add</button></div>
  <div class="tools" style="margin:0 0 8px"><input type="text" class="search" id="fSearch" placeholder="Filter this folder… (press Enter to search all folders)"><button class="btn small" id="fSearchAll">Search all folders</button></div>
  <div id="fSearchHead"></div>
  <p class="small muted legend"><span class="st in">✔ going in</span> · <span class="st partial">◐ partly (orange dash)</span> · <span class="st out">✖ left out (greyed)</span> · <span class="st empty">○ folder only (greyed): just the empty folder, to keep Batocera's layout</span> · <span class="sw"></span>orange edge: <span class="pill chg">changed by you</span> or <span class="pill chg">changes inside</span> · <span class="pill sv">added</span> from your computer · <span class="pill pk">picked game</span> from the Systems or Extras step · <span class="pill pk">listed in a gamelist.xml</span>: artwork an included system keeps outside its folder. Folders added from your computer are copied with everything in them.</p>
  <div class="card xcard"><table class="xtable"><tbody id="fBody"></tbody></table></div>
</section>

<section id="openimg">
  <h2>Edit an existing image</h2>
  <p class="lead">Add games, pull out save files or tidy up an image you built before. Choose the image to open.</p>
  <div id="imgList"></div>
  <div class="card"><h3>Somewhere else?</h3>
    <div class="tools"><input type="text" id="imgPath" placeholder="/path/to/batocera.img"><button class="btn small" id="imgBrowse">Browse…</button><button class="btn small primary" id="imgOpenPath">Open</button></div></div>
  <div class="notice info small">Opening an image needs your password, because it's attached like a drive. Close it here before booting it, or copying or moving the file.</div>
  <div class="notice info small">💡 <b>Image on a USB stick?</b> Pulling out saves or adding a few games works fine where it is. For bigger jobs (shrinking, growing by a lot, or adding folders with thousands of small files) it's often much quicker to edit a copy on your computer. This app doesn't copy the image for you: copy it yourself with your file manager (to your Downloads or Desktop folder, so it's listed here), open the copy here, and when you've closed it, copy it back over the original on the USB stick.</div>
  <div id="openBox" class="card" hidden><span class="spin"></span><span id="openText"></span></div>
</section>

<section id="edit">
  <h2 id="eTitle"></h2><p class="lead" id="eSub"></p>
  <div class="notice info small" id="eUsbTip" hidden></div>
  <div class="notice warn small" id="ePrivacy" style="margin:0 0 12px"></div>
  <div class="card"><div class="spacebar"><div id="eUsed"></div></div>
    <div class="xbar" style="margin:8px 0 0"><p class="small" id="eSpace" style="margin:0"></p><span class="spacer"></span><button class="btn small" id="eBackup">Back up saves…</button><button class="btn small" id="eSync">Sync saves…</button><button class="btn small" id="eResize">Resize image…</button></div>
    <div id="bkBox" class="subpanel" hidden>
      <h3 style="margin:0 0 6px">Back up saves</h3>
      <p class="small muted" style="margin:0 0 10px">Saves a zip of the image's <b>saves</b> folder on your computer, then reads it back to make sure it opens.</p>
      <div class="xtype" style="margin:0"><input type="text" id="bkDest"><button class="btn small" id="bkBrowse">Browse…</button><button class="btn small primary" id="bkGo">Back up now</button><button class="btn small" id="bkCancel">Cancel</button></div>
    </div>
    <div id="syBox" class="subpanel" hidden>
      <h3 style="margin:0 0 6px">Sync saves with your Batocera drive</h3>
      <p class="small muted" style="margin:0 0 10px">Copies the newest version of each save across, so this image and your Batocera USB drive both have your latest progress. Nothing is ever deleted (so a save you deleted on one side comes back from the other), and you'll see exactly what would change before anything does.</p>
      <div id="syDrives"></div>
      <div class="xtype" style="margin:8px 0 0"><input type="text" id="syPath" placeholder="…or type the drive's SHARE folder, e.g. /run/media/you/SHARE"><button class="btn small" id="syBrowse">Browse…</button></div>
      <p style="margin:10px 0 0;display:flex;gap:8px"><button class="btn small primary" id="syCompare">Compare saves</button><button class="btn small" id="syCancel">Cancel</button></p>
      <div id="syPlan"></div>
    </div>
    <div id="rsBox" hidden style="margin-top:14px;border-top:1px solid var(--line);padding-top:14px">
      <h3 style="margin:0 0 6px">Resize image</h3>
      <p class="small muted" style="margin:0 0 12px">Choose how much free space the image should have. <b>Grow</b> it to make room for more games, or <b>shrink</b> it to give space back to your drive after removing things. Everything in the image is kept, and Batocera won't notice the difference.</p>
      <div class="rec"><input type="number" id="rsFree" min="0.5" step="0.5"><span>GB free</span><button class="btn small primary" id="rsGo">Resize</button><button class="btn small" id="rsCancel">Cancel</button></div>
      <p class="small" id="rsPreview" style="margin:12px 0 0"></p>
      <div class="notice warn small" id="rsWarn" hidden>Shrinking moves data around inside the image. The image is checked first and this is normally safe, but if the computer loses power or the drive is unplugged part-way through, the image can be damaged. If anything in it can't be replaced, copy it to your computer first, such as your <b>saves</b> folder.</div>
    </div></div>
  <div class="xbar"><div class="crumbs" id="eCrumbs"></div><span class="spacer"></span>
    <button class="btn small" id="eAddFiles">Add files…</button><button class="btn small" id="eAddFolder">Add folder…</button><button class="btn small" id="eMkdir">New folder</button></div>
  <div class="xtype" id="eType" hidden><input type="text" id="eTypePath" placeholder="No file chooser available: type the full path of a file or folder on your computer"><button class="btn small" id="eTypeAdd">Add</button></div>
  <div class="tools" style="margin:0 0 8px"><input type="text" class="search" id="eSearch" placeholder="Filter this folder… (press Enter to search the whole image)"><button class="btn small" id="eSearchAll">Search whole image</button></div>
  <div id="eSearchHead"></div>
  <div class="xbar"><label class="small muted" style="display:flex;gap:8px;align-items:center"><input type="checkbox" id="eAll"> <span id="eSel">Nothing selected</span></label><span class="spacer"></span>
    <button class="btn small" id="eExtract" disabled>Copy to my computer…</button><button class="btn small danger" id="eDelete" disabled>Delete…</button></div>
  <div class="card" id="eProg" hidden><p id="eProgText" style="margin:0 0 8px"></p><div class="progress" id="eBar"><div></div></div>
    <p style="margin:10px 0 0"><button class="btn small" id="eStop">Stop</button></p></div>
  <div class="card xcard"><table class="xtable"><tbody id="eBody"></tbody></table></div>
</section>

<section id="space">
  <h2>Where to save, and free space</h2>
  <p class="lead">Saving straight onto your Ventoy drive means it's ready to boot as soon as it's built.</p>
  <div class="card"><h3>Save the image to</h3><div id="placeList"></div>
    <div class="tools"><input type="text" id="folder" placeholder="Folder"><button class="btn small" data-browse="folder">Browse…</button><button class="btn small" id="spaceRecheck" title="Look again for drives and free space, for example after plugging in a drive or deleting files">🔄 Refresh</button></div>
    <div class="tools"><span class="muted small" style="min-width:80px">File name</span><input type="text" id="fname" value="batocera.img" style="max-width:320px"></div>
    <div id="folderNote"></div>
    <div id="destMsg"></div>
  </div>
  <div id="writeBox"></div>
  <div class="card">
    <h3>Free space (for saves and more)</h3>
    <p class="muted small">Batocera saves into the image itself, so it needs free space built in. Batocera can't make the image bigger by itself, so choose enough for now. <b>You can change it later</b>: on the welcome page choose <b>Edit an existing image</b>, then <b>Resize image</b>. It's used for new saves, save states and memory cards, screenshots and recordings, shader caches, temporary files, downloads (themes, scraped artwork, game and content downloads), Batocera updates (downloaded here before they're installed) and anything you add later from inside Batocera. Leaving room also keeps Batocera running smoothly: a completely full drive can cause errors and failed saves.</p>
    <div class="rec"><input type="number" id="spare" min="1" step="1"><span>GB</span><span class="pill" id="recPill"></span><button class="btn small" id="useRec">Use recommended</button></div>
    <ul class="small muted" id="advice"></ul>
    <div class="notice warn small" id="growNote">⚠️ <b>Planning to add games, or download artwork, themes or other content from inside Batocera?</b> That needs space on top of this recommendation, so add some now. If it runs out, you can grow the image later: on the welcome page choose <b>Edit an existing image</b>, then <b>Resize image</b>.</div>
  </div>
  <div class="card"><h3>Image size</h3><table class="break" id="breakdown"></table></div>
  <div id="overwriteBox"></div>
</section>

<section id="review">
  <h2 id="buildTitle">Ready to build</h2>
  <p class="lead" id="buildLead">Check the details, then build. You'll be asked for your password, because reading and writing disks needs administrator rights.</p>
  <div class="card" id="reviewCard"></div>
  <div class="card" id="progressCard" hidden>
    <ul class="stagelist" id="stageList"></ul>
    <div class="progress" id="pbar"><div></div></div>
    <p class="small muted" id="ptext"></p>
    <div class="log" id="log"></div>
  </div>
</section>

<section id="done">
  <div class="center"><div class="big" id="doneIcon">🎉</div><h2 id="doneTitle">Your image is ready</h2><p class="lead" id="donePath"></p></div>
  <div id="doneStatus"></div>
  <div id="verifyLater"></div>
  <div class="card"><h3>Next steps</h3><ol id="nextSteps"></ol><button class="btn small" id="openF">Open the folder</button></div>
  <details id="doneReport"><summary>What went into the image</summary><div class="rsec" id="doneSections"></div></details>
  <div class="notice warn small" id="splashNote" hidden></div>
  <div class="card" id="doneLauncher" hidden><h3>Start it with one click next time</h3>
    <button class="btn small" id="launcherBtn2">Add to app menu</button></div>
</section>

</main>
<div class="bar-actions"><div class="inner">
  <button class="btn" id="backBtn">Back</button>
  <span class="summary" id="footSummary"></span><span class="spacer"></span>
  <button class="btn primary" id="nextBtn">Get started</button>
</div></div>

<script>
const T="__TOKEN__";
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const pl=(n,w)=>n+" "+w+(n===1?"":"s");
function speed(t){const x=[];if(t.rate!=null)x.push(gb(t.rate)+"/s");if(t.files)x.push(`${t.files[0].toLocaleString()} of ${t.files[1].toLocaleString()} files`);return x.length?" · "+x.join(" · "):""}
function gb(b){b=+b||0;if(b>=1073741824)return(b/1073741824).toFixed(1)+" GB";if(b>=1048576)return(b/1048576).toFixed(1)+" MB";return b>0&&b<1024?"<1 KB":Math.round(b/1024)+" KB"}
async function api(name,data){
  const r=await fetch("/api/"+name,{method:"POST",headers:{"Content-Type":"application/json","X-Token":T},body:JSON.stringify(data||{})});
  const j=await r.json(); if(j.error) throw new Error(j.error); return j;
}
function toast(msg,kind){const t=$("#toast");t.innerHTML=msg?`<div class="notice ${kind||"bad"}">${esc(msg)}</div>`:"";if(msg)setTimeout(()=>{if(t.textContent.includes(msg))t.innerHTML=""},9000)}
// Clicks, key presses and scrolling count as activity: administrator access closes after IDLE_MINUTES without
// any, unless something is running. The page's own automatic checks don't count.
let lastAct=Date.now();
["pointerdown","keydown","wheel","touchstart","input"].forEach(ev=>document.addEventListener(ev,()=>{lastAct=Date.now()},{capture:true,passive:true}));
setInterval(()=>api("ping",{idle:Date.now()-lastAct}).then(r=>{if(r&&r.locked&&!S.lockShown)showLocked()}).catch(()=>{}),4000);
async function showLocked(){
  S.lockShown=true;S.init.authed=false;
  const img=S.page==="edit"&&S.edit&&S.edit.info;
  await ask(`🔒 Closed after ${S.init.idle_minutes} minutes without activity`,`<div class="notice info" style="margin:0">
    <p style="margin:0 0 8px">Nothing happened on this page for ${S.init.idle_minutes} minutes, so for your security the administrator access was closed${img?", and the image was closed safely":""}.</p>
    <p style="margin:0 0 8px"><b>That's the only reason.</b> Nothing else has happened, and nothing was lost: your choices are still here.</p>
    <p style="margin:0">Choose <b>Continue</b> and enter your password to carry on where you left off.</p></div>`,[{label:"Continue",value:true,cls:"primary"}]);
  unlock();
}
async function unlock(){
  $("#askTitle").textContent="🔑 Your password is needed again";
  $("#askBody").innerHTML=`<p>${esc(S.init.idle_text)}</p><p class="small muted"><span class="spin"></span><span id="ulText">Waiting for your password…</span></p>`;
  $("#askBtns").innerHTML="";$("#askModal").hidden=false;
  let r;
  try{r=await api("unlock",{})}
  catch(e){$("#askModal").hidden=true;toast(e.message);return showLocked()}
  if(r.image&&S.page==="edit")S.reopen={image:r.image,folder:S.edit.path||""};
  if(S.reopen){  // the image is opened again with its own password prompt; the explanation stays on screen
    try{$("#ulText").textContent="Opening the image again (your password may be asked for)…";await openImage(S.reopen.image);if(S.reopen.folder)await listEdit(S.reopen.folder);S.reopen=null}
    catch(e){$("#askModal").hidden=true;toast(e.message);return showLocked()}
  }
  try{if(r.rescan){S.init.authed=true;if(S.scan&&["systems","extras","files","space","review"].includes(S.page))await rescanKeep()}}
  catch(e){toast(e.message)}
  $("#askModal").hidden=true;S.lockShown=false;lastAct=Date.now();
}
// After administrator access was closed: read the drive again, keeping every choice made so far.
async function rescanKeep(){
  $("#askTitle").textContent="Reading your drive again…";
  $("#askBody").innerHTML=`<p class="small muted"><span class="spin"></span><span id="rsText">Scanning…</span></p>`;$("#askModal").hidden=false;
  if(S.drive)await api("use_drive",{disk:S.drive.disk});else await api("use_paths",{boot:$("#bootPath").value,share:$("#sharePath").value});
  const res=await waitTask(t=>{const e=$("#rsText");if(e)e.textContent=(t.text||"Scanning…")+(t.files?` ${t.files.toLocaleString()} files`:"")});
  S.scan=res;
  if(S.page==="files")await refreshFiles();else if(S.page==="space")await requestEstimate();else if(S.page==="review")await goReview();
}

const FLOWS={build:["welcome","check","drive","systems","extras","files","space","review","done"],edit:["welcome","check","openimg","edit"]};
let ORDER=FLOWS.build;
const LABELS={welcome:"Welcome",check:"Check",drive:"Drive",systems:"Systems",extras:"Extras",files:"Files",space:"Free space",review:"Build",done:"Done",openimg:"Open image",edit:"Edit"};
const S={page:"welcome",init:null,scan:null,mode:"all",inc:new Set(),pick:{},titles:{},games:null,sel:{fav:new Set(),col:new Set(),sav:new Set()},cols:[],
  folder:"",spare:null,est:null,building:false,overwrite:false,flow:"build",ov:{},adds:[],fpath:"",
  edit:{open:false,path:"",sel:new Set(),info:null,items:[]}};
function setFlow(f){S.flow=f;ORDER=FLOWS[f];$("#steps").innerHTML=ORDER.map(p=>`<span data-p="${p}">${LABELS[p]}</span>`).join("")}
setFlow("build");

function show(p){
  if(p==="welcome"&&S.page!=="welcome"&&S.init)showLeftovers();  // anything built here and not yet copied
  if(p==="space"){  // drives and free space are re-checked every few seconds while this step is open
    clearInterval(S.driveTimer);S.driveTimer=setInterval(recheckDrives,4000);
    if(S.page!=="space"&&S.est)setTimeout(()=>recheckDrives().then(()=>S.est&&requestEstimate()),0);}  // coming back: refresh now
  S.page=p; $$("section").forEach(s=>s.classList.toggle("show",s.id===p));
  const i=ORDER.indexOf(p);
  $$("#steps span").forEach(s=>{const j=ORDER.indexOf(s.dataset.p);s.className=j===i?"on":(j<i?"done":"")});
  window.scrollTo(0,0); toast(""); foot(); pins();
}
// Pinned banners: running size on the Systems and Extras steps; arcade warning on Extras.
function arcadeNow(){
  const set=new Set(Object.keys(picks()).filter(n=>(S.sysList||[]).some(s=>s.name===n&&s.arcade)));
  if(S.page==="extras")(S.arcExtras||[]).forEach(n=>set.add(n));
  return [...set].sort();
}
// The pinned banners sit above the page's content: when they grow or shrink (the arcade warning
// appearing, the size line wrapping), move the page by the same amount so what you're looking at stays put.
function steady(fn){
  const sec=$("section.show"),y=window.scrollY,t=sec?sec.getBoundingClientRect().top:0;fn();
  if(sec&&y>0){const d=sec.getBoundingClientRect().top-t;if(d)window.scrollBy(0,d)}
}
function pins(){steady(pinsNow)}
function pinsNow(){
  const arcList=S.scan?arcadeNow():[];$("#arcSys").textContent=arcList.join(", ");
  if(S.arcadeWarning)$("#arcWhy").textContent=S.arcadeWarning;
  $("#arcLabel").textContent=S.page==="systems"?"Arcade games picked":"Arcade games selected";
  const p=S.page,size=["systems","extras","files"].includes(p)&&!!S.scan,arc=(p==="systems"||p==="extras")&&arcList.length>0;
  $("#sizePin").hidden=!size;$("#arcadeWarn").hidden=!arc;
  $("#pins").classList.toggle("none",!size&&!arc);$("#pins").style.top=$("header").offsetHeight+"px";
  if(size)updateSize();
}
let sizeTimer=null,sizeSeq=0;
function updateSize(){clearTimeout(sizeTimer);sizeTimer=setTimeout(async()=>{
  const seq=++sizeSeq,extras=S.page==="extras"||S.page==="files";
  try{const r=await api("size",{selected:selected(),picks:picks(),games:extras?chosenGames().map(g=>g.key):[],overrides:S.ov,adds:S.adds});if(seq!==sizeSeq)return;
    steady(()=>$("#sizePin").innerHTML=`<span>📦 Image size so far: <b>${esc(r.size_h)}</b> <span class="free">+ ${r.rec} GB free space</span> = about <b>${esc(r.total_h)}</b></span>
      <span class="small grow" style="text-align:right">BATOCERA ${esc(r.boot_h)} · games and data ${esc(r.data_h)}${r.games?` (incl. ${pl(r.games,"extra game")}, ${esc(r.games_h)})`:""}</span>
      <span class="small" style="flex-basis:100%;opacity:.85">The free space is the recommended amount; you choose it later. It holds new saves and gives Batocera room to breathe: temporary files, downloads, screenshots, shader caches and anything you add later.${extras?"":" Favourites, collections or saved games you add next come on top."}</span>`)}catch(e){}},250)}
function foot(){
  const p=S.page,back=$("#backBtn"),next=$("#nextBtn");
  if(["systems","extras","files"].includes(p)&&S.scan&&!$("#sizePin").hidden)updateSize();
  back.hidden=["welcome","done","edit"].includes(p)||S.building; next.hidden=false; next.disabled=false; $("#footSummary").textContent="";
  next.textContent={welcome:"Build a new image",check:"Continue",drive:"Use this drive",systems:"Continue",extras:"Continue",files:"Continue",space:"Review",review:"Build image",done:"Close",openimg:"Open image",edit:"Close image"}[p];
  if(p==="openimg")next.disabled=!$("#imgPath").value.trim();
  if(p==="files"&&S.fsum){const x=S.fsum;$("#footSummary").textContent=x.overrides||x.adds?`${pl(x.overrides,"change")} (${x.delta_h})${x.adds?` · ${x.adds} added from your computer (${x.add_h})`:""}`:"No changes: everything as chosen in the earlier steps"}
  if(p==="edit"&&S.edit.info){const i=S.edit.info;$("#footSummary").textContent=`${i.free_h} free of ${i.total_h}`}
  if(p==="check") next.disabled=!!(S.init&&S.init.missing.length);
  if(p==="drive") next.disabled=!S.drive&&!manualReady();
  if(p==="systems"){const sel=selected();const b=sel.reduce((a,n)=>a+sysBytes(n),0);const np=pickTotal();
    $("#footSummary").textContent=`${sel.length} of ${S.sysList.length} systems · ${gb(b)}${np?` + ${pl(np,"picked game")}`:""}`;
    if(arcadeNow().length)$("#footSummary").insertAdjacentHTML("beforeend",' · <span style="color:var(--warn)">⚠ includes picked arcade games</span>')}
  if(p==="extras"&&S.games){const g=chosenGames(),lk=lockedGames().length;$("#footSummary").textContent=`Adding ${pl(g.length,"game")} · ${gb(g.reduce((a,x)=>a+x.bytes,0))}`+(lk?` · ${lk} more already included`:"");
    if(g.some(x=>(S.arcade||[]).includes(x.system)))$("#footSummary").insertAdjacentHTML("beforeend",' · <span style="color:var(--warn)">⚠ includes arcade games</span>')}
  if(p==="space"){next.disabled=!(S.est&&S.est.fits&&!(S.est.dest&&S.est.dest.exists&&!S.overwrite));
    if(S.est)$("#footSummary").textContent="Image size "+S.est.size_h}
  if(p==="review"&&S.building){next.textContent="Cancel";next.classList.remove("primary")}else next.classList.add("primary");
  if(p==="review"&&S.failed){next.textContent=S.copyFailed?"Build again from the start":"Try again"}
}
$("#backBtn").onclick=()=>{const i=ORDER.indexOf(S.page);let p=ORDER[i-1];if(p==="check"&&S.init&&!S.init.missing.length)p="welcome";
  if(p==="files"){goFiles().catch(e=>toast(e.message));return}
  if(S.page==="review"){$("#progressCard").hidden=true;$("#reviewCard").hidden=false;S.failed=false}show(p)};
$("#nextBtn").onclick=()=>{const fn={welcome:()=>{setFlow("build");return goCheck()},check:()=>S.flow==="edit"?goOpenImg():goDrive(),drive:useDrive,systems:goExtras,extras:goFiles,files:goSpace,space:goReview,review:reviewAction,done:closeApp,
    openimg:()=>openImage($("#imgPath").value),edit:closeImage}[S.page];
  Promise.resolve().then(fn).catch(e=>toast(e.message))};

async function waitTask(cb){const t0=Date.now();for(;;){const t=await api("task");cb&&cb(t);if(!t.running){if(Date.now()-t0>30000)flagTab(t.error?"✖ Didn't finish":"✔ Finished");if(t.error)throw new Error(t.error);return t.result}await sleep(400)}}
// Shown in the tab's title until the page is looked at again (the desktop notification may not exist).
function flagTab(text){if(!document.hidden)return;const old=S.title||(S.title=document.title);document.title=text+" · "+old;
  const back=()=>{if(!document.hidden){document.title=old;document.removeEventListener("visibilitychange",back)}};document.addEventListener("visibilitychange",back)}

// ---- welcome / check ----
// Header: this app's version · this computer's system · the Batocera version on the drive or image
function setVer(bv){if(!S.init)return;$("#ver").textContent="v"+S.init.version+" · "+S.init.distro+(bv?" · Batocera "+bv:"");
  $("#ver").title=bv?"Batocera "+bv+" (from system/data.version on the drive or image)":""}
async function boot(){
  S.init=await api("init");setVer(null);
  $("#launcherCard").hidden=S.init.launcher; show("welcome");showLeftovers();
}
async function addLauncher(btn){try{const r=await api("launcher");btn.textContent="Added ✔";btn.disabled=true;toast("Added to your app menu as 'Batocera to Ventoy'","ok")}catch(e){toast(e.message)}}
$("#launcherBtn").onclick=e=>addLauncher(e.target);
$("#buildStart").onclick=()=>{setFlow("build");goCheck().catch(e=>toast(e.message))};
$("#editStart").onclick=()=>{setFlow("edit");goCheck().catch(e=>toast(e.message))};$("#launcherBtn2").onclick=e=>addLauncher(e.target);
async function goCheck(){
  S.init=await api("init");
  if(!S.init.missing.length){return S.flow==="edit"?goOpenImg():goDrive()}
  $("#checkList").innerHTML=`<li>${esc(S.init.distro)} with Python ${esc(S.init.python)}</li>`+S.init.missing.map(t=>`<li class="bad">Missing: <b>${esc(t)}</b></li>`).join("");
  $("#installBox").innerHTML=S.init.install.length?`<div class="card"><h3>Install the missing tools</h3><p class="muted small">This runs:</p>${S.init.install.map(c=>`<p><code>${esc(c)}</code></p>`).join("")}<p class="muted small">${esc(S.init.install_note||"")}</p>${S.init.can_install?'<button class="btn primary" id="instBtn">Install now</button>':'<p class="muted">Run the command above in a terminal, then click Check again.</p>'} <button class="btn" id="recheck">Check again</button><p id="instMsg"></p></div>`
    :`<div class="notice warn">${esc(S.init.install_note)}</div>`;
  show("check");
  const ib=$("#instBtn");if(ib)ib.onclick=async()=>{ib.disabled=true;$("#instMsg").innerHTML='<span class="spin"></span>Installing… (enter your password when asked)';
    try{await api("install");await waitTask();toast("Installed","ok");goCheck()}catch(e){$("#instMsg").textContent="";toast(e.message);ib.disabled=false}};
  const rc=$("#recheck");if(rc)rc.onclick=()=>goCheck().catch(e=>toast(e.message));
}

// ---- drive ----
function manualReady(){return !$("#manualBox").hidden&&$("#bootPath").value.trim()&&$("#sharePath").value.trim()}
async function goDrive(){show("drive");await scanDrives()}
async function scanDrives(){
  const r=await api("drives");S.drive=null;
  const list=r.image?[{disk:r.image,model:"Image file",size_h:"",boot:"BATOCERA",share:"SHARE",tran:""}]:r.drives;
  $("#driveList").innerHTML=list.map((d,i)=>`<div class="drive" data-i="${i}"><div class="icon">💾</div><div><b>${esc(d.model)}</b> <span class="muted">${esc(d.size_h)} ${esc(d.tran)}</span>
    <div class="meta">${esc(d.disk)} · BATOCERA ${esc(d.boot)} · SHARE ${esc(d.share)}${d.share_mount?" (mounted at "+esc(d.share_mount)+")":""}</div></div></div>`).join("");
  $("#driveNone").hidden=list.length>0;
  $("#mountedList").innerHTML=r.mounted.map(m=>`<button class="btn small" data-m="${esc(m.mount)}" title="${esc(m.node+' '+m.fstype)}">${esc(m.label||m.node)} · ${esc(m.mount)}</button>`).join("")||'<span class="muted small">None found</span>';
  $$("#mountedList [data-m]").forEach(b=>b.onclick=()=>{const t=/batocera/i.test(b.textContent)?"#bootPath":($("#bootPath").value?"#sharePath":"#bootPath");$(t).value=b.dataset.m;foot()});
  $$(".drive").forEach(el=>el.onclick=()=>{$$(".drive").forEach(x=>x.classList.remove("sel"));el.classList.add("sel");S.drive=list[+el.dataset.i];foot()});
  if(list.length===1){$(".drive").click()}
  foot();
}
$("#rescanBtn").onclick=()=>scanDrives().catch(e=>toast(e.message));
$("#manualBtn").onclick=()=>{$("#manualBox").hidden=false;foot()};
$("#exitBtn").onclick=()=>closeApp();
["#bootPath","#sharePath"].forEach(s=>$(s).oninput=foot);
$$("[data-browse]").forEach(b=>b.onclick=async()=>{const id=b.dataset.browse;try{const r=await api("pick_folder",{title:"Choose a folder",start:$("#"+id).value||"~"});
  if(r.unavailable){toast("No folder picker is available on this system; type the path instead.","info");$("#"+id).focus()}else if(r.path){$("#"+id).value=r.path;$("#"+id).dispatchEvent(new Event("input"));foot()}}catch(e){toast(e.message)}});
async function useDrive(){
  if(!await privacyOk()||!await authorise())return;
  $("#scanBox").hidden=false;$("#nextBtn").disabled=true;
  try{
    if(S.drive)await api("use_drive",{disk:S.drive.disk});else await api("use_paths",{boot:$("#bootPath").value,share:$("#sharePath").value});
    const res=await waitTask(t=>{$("#scanText").textContent=(t.text||"Scanning…")+(t.files?` ${t.files.toLocaleString()} files`:"")});
    S.scan=res;S.arcadeWarning=res.arcade_warning;setVer(res.batocera);
    const bz=(res.bezel_info||[]).filter(b=>b.folder);
    $("#bezelNote").innerHTML=bz.length?"Bezels kept per system: "+bz.map(b=>`<code>${esc(b.folder)}</code> (${esc(b.systems.slice(0,8).join(", "))}${b.systems.length>8?"…":""}${b.chosen_for.length?"; chosen in batocera.conf for "+esc(b.chosen_for.join(", ")):""})`).join("; ")+". Each system's bezels only go into the image with that system."
      :"No per-system bezel folders were found in decorations, so everything there is copied.";S.sysList=res.systems.filter(s=>s.games>0);S.bytes={};res.systems.forEach(s=>S.bytes[s.name]=s.bytes+s.extra_bytes);
    S.games=null;S.pick={};S.titles={};S.inc=new Set(S.sysList.map(s=>s.name));S.sel=null;S.ov={};S.adds=[];S.fpath="";S.verify=false;
    S.rem=res.remembered||null;renderRemember();renderSys();$("#emptyNote").textContent=(res.systems.length-S.sysList.length)?`${pl(res.systems.length-S.sysList.length,"folder")} without games hidden (still created, empty).`:"";
    show("systems");
  }finally{$("#scanBox").hidden=true;foot()}
}

// ---- systems ----
function sysBytes(n){return S.bytes[n]||0}
// An arcade flag that explains itself: hover, focus or tap to read why arcade games need care
function arcFlag(label){return `<span class="pill fav arcflag" tabindex="0" role="button" aria-label="${esc(label)}: what this means">${esc(label)}<span class="tip" role="tooltip"><b>Arcade games may need other files to start</b>${esc(S.arcadeWarning||"")}</span></span>`}
document.addEventListener("click",e=>{const f=e.target.closest(".arcflag");
  $$(".arcflag.show").forEach(x=>{if(x!==f)x.classList.remove("show")});
  if(f){e.preventDefault();e.stopPropagation();f.classList.toggle("show")}},true);
document.addEventListener("keydown",e=>{if(e.key==="Escape"){$$(".arcflag.show").forEach(x=>x.classList.remove("show"));const a=document.activeElement;if(a&&a.classList.contains("arcflag"))a.blur()}});
// Choices from the last image built from this drive, offered once on the Systems step.
function renderRemember(){
  const r=S.rem,b=$("#rememberBox");if(!r){b.innerHTML="";return}
  const img=r.image?r.image.split("/").pop():"",nsys=(r.selected||[]).length,npick=Object.values(r.picks||{}).reduce((a,x)=>a+x.length,0);
  b.innerHTML=`<div class="notice info"><b>You've built an image from this drive before</b>${img?`: <code>${esc(img)}</code>`:""} on ${new Date(r.saved*1000).toLocaleDateString()}.
    Start from the same choices (${pl(nsys,"system")}${npick?`, ${pl(npick,"picked game")}`:""}, extras, file changes and free space)? You can still change anything.
    <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap"><button class="btn small primary" id="remUse">Use the same choices</button><button class="btn small" id="remNo">Start fresh</button><button class="btn small" id="remForget">Forget them</button></div></div>`;
  $("#remUse").onclick=()=>applyRemembered().catch(e=>toast(e.message));
  $("#remNo").onclick=()=>{S.rem=null;renderRemember()};
  $("#remForget").onclick=()=>{api("forget_choices").catch(()=>{});S.rem=null;renderRemember();toast("Forgotten. Nothing is remembered for this drive until you build again.","info")};
}
async function applyRemembered(){
  const r=S.rem,names=new Set(S.sysList.map(s=>s.name));
  const sel=(r.selected||[]).filter(n=>names.has(n)),gone=(r.selected||[]).length-sel.length;
  S.inc=new Set(sel);S.pick={};Object.entries(r.picks||{}).forEach(([n,ks])=>{if(names.has(n)&&ks.length)S.pick[n]=new Set(ks)});
  const g=r.sel||{};S.sel={fav:new Set(g.fav||[]),col:new Set(g.col||[]),sav:new Set(g.sav||[])};  // checked against the drive on the Extras step
  S.ov=Object.assign({},r.overrides||{});S.fpath="";
  let adds=r.adds||[],lost=0;
  if(adds.length){const info=await api("paths_info",{paths:adds.map(a=>a.src)});const ok=new Set(info.paths.filter(x=>x.exists&&x.readable).map(x=>x.path));
    lost=adds.filter(a=>!ok.has(a.src)).length;adds=adds.filter(a=>ok.has(a.src))}
  S.adds=adds;S.remSpace={spare:r.spare,folder:r.folder,name:r.name};S.verify=!!r.verify;S.rem=null;renderRemember();renderSys();
  const notes=[];if(gone)notes.push(`${pl(gone,"system")} no longer on the drive`);if(lost)notes.push(`${pl(lost,"added item")} no longer on your computer`);
  toast("Using your choices from last time"+(notes.length?" ("+notes.join("; ")+" skipped)":"")+".","ok");
}
function selected(){return S.sysList.filter(s=>S.inc.has(s.name)).map(s=>s.name)}
function picks(){const o={};Object.entries(S.pick).forEach(([n,set])=>{if(set.size&&!S.inc.has(n))o[n]=[...set]});return o}
function pickTotal(){return Object.values(picks()).reduce((a,l)=>a+l.length,0)}
function renderSys(){
  const q=$("#sysSearch").value.trim().toLowerCase();
  $("#sysGrid").innerHTML=S.sysList.filter(s=>!q||s.name.toLowerCase().includes(q)).map(s=>{const on=S.inc.has(s.name),np=on?0:(S.pick[s.name]?S.pick[s.name].size:0);
    const games=on?pl(s.games,"game"):(np?`${np} of ${s.games} picked`:pl(s.games,"game"));
    return `<div class="sys ${on?"on":(np?"part":"")}" title="${esc(s.name)}${s.extra_bytes?": includes custom bezels":""}"><label class="main"><input type="checkbox" data-n="${esc(s.name)}" ${on?"checked":""}><span class="nm">${esc(s.name)}</span><span class="sz">${esc(s.size)}<br>${games}</span></label><button class="pickbtn" data-pick="${esc(s.name)}">${np?"Change games…":"Choose games…"}</button></div>`}).join("");
  $$("#sysGrid input").forEach(c=>{const n=c.dataset.n;c.indeterminate=!S.inc.has(n)&&!!(S.pick[n]&&S.pick[n].size);
    c.onchange=()=>{if(c.checked)S.inc.add(n);else S.inc.delete(n);delete S.pick[n];renderSys()}});
  $$("#sysGrid [data-pick]").forEach(b=>b.onclick=()=>openPicker(b.dataset.pick).catch(e=>toast(e.message)));
  foot();pins();
}
// ---- per-system game picker ----
const PK={sys:null,list:[],shown:200};
async function openPicker(name){
  PK.sys=name;PK.shown=200;$("#pkTitle").textContent=name+": choose games";$("#pkSearch").value="";
  $("#pkList").innerHTML='<p><span class="spin"></span>Reading the game list…</p>';$("#pkCount").textContent="";$("#pkArc").innerHTML="";$("#picker").hidden=false;
  if(!S.titles[name])S.titles[name]=await api("titles",{system:name});
  PK.list=S.titles[name].games;
  if(!S.pick[name])S.pick[name]=new Set(S.inc.has(name)?PK.list.map(g=>g.key):[]);
  S.inc.delete(name);renderPicker();$("#pkSearch").focus();
}
function pkFiltered(){const q=$("#pkSearch").value.trim().toLowerCase();return q?PK.list.filter(g=>g.name.toLowerCase().includes(q)):PK.list}
function renderPicker(){
  const set=S.pick[PK.sys],f=pkFiltered(),show=f.slice(0,PK.shown);
  $("#pkList").innerHTML=show.length?show.map(g=>`<label class="game"><input type="checkbox" data-pk="${esc(g.key)}" ${set.has(g.key)?"checked":""}><span class="gn">${esc(g.name)}</span>${g.fav?'<span class="pill fav">★ favourite</span>':""}<span class="muted small">${esc(g.size)}</span></label>`).join(""):'<p class="muted">No games match that search.</p>';
  $("#pkMore").hidden=f.length<=PK.shown;$("#pkMore").textContent=`Show more (${(f.length-PK.shown).toLocaleString()} more)`;
  $$("#pkList [data-pk]").forEach(c=>c.onchange=()=>{c.checked?set.add(c.dataset.pk):set.delete(c.dataset.pk);pkSummary()});
  pkSummary();
}
function pkSummary(){
  const set=S.pick[PK.sys],picked=PK.list.filter(g=>set.has(g.key)),f=pkFiltered();
  $("#pkCount").innerHTML=`<b>${picked.length}</b> of ${pl(PK.list.length,"game")} picked · ${gb(picked.reduce((a,g)=>a+g.bytes,0))} with artwork`+(f.length!==PK.list.length?` <span class="muted">· showing ${f.length.toLocaleString()} matching</span>`:"");
  const t=S.titles[PK.sys];
  $("#pkArc").innerHTML=t.arcade&&picked.length?`<div class="notice warn" style="margin:6px 0"><b>⚠ Arcade system: check picked games start</b><br><span class="small">${esc(t.arcade_warning||"")}</span></div>`:"";
}
$("#pkSearch").oninput=()=>{PK.shown=200;renderPicker()};
$("#pkMore").onclick=()=>{PK.shown+=400;renderPicker()};
$("#pkAll").onclick=()=>{pkFiltered().forEach(g=>S.pick[PK.sys].add(g.key));renderPicker()};
$("#pkNone").onclick=()=>{pkFiltered().forEach(g=>S.pick[PK.sys].delete(g.key));renderPicker()};
$("#pkWhole").onclick=()=>{S.inc.add(PK.sys);delete S.pick[PK.sys];closePicker()};
function closePicker(){
  const n=PK.sys,set=S.pick[n];
  if(set&&PK.list.length&&set.size===PK.list.length){S.inc.add(n);delete S.pick[n]}  // everything picked = whole system
  else if(set&&!set.size)delete S.pick[n];
  $("#picker").hidden=true;PK.sys=null;renderSys();
}
$("#pkDone").onclick=closePicker;
$("#picker").onclick=e=>{if(e.target.id==="picker")closePicker()};
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!$("#picker").hidden)closePicker()});
$("#sysSearch").oninput=renderSys;
$("#allBtn").onclick=()=>{S.sysList.forEach(s=>S.inc.add(s.name));renderSys()};
$("#noneBtn").onclick=()=>{S.inc.clear();renderSys()};
async function goExtras(){
  const sel=selected();
  if(!sel.length&&!pickTotal()&&!confirm("No systems or games are selected. Only favourites, collection games and games with saves (next step) would be included. Continue?"))return;
  $("#extrasBody").innerHTML='<div class="card"><span class="spin"></span>Reading game lists…</div>';show("extras");
  await api("candidates",{selected:sel});const r=await waitTask();
  S.games=r.games;S.cols=r.collections||[];S.arcade=r.arcade||[];S.arcadeWarning=r.arcade_warning;
  // Each section keeps its own ticks. Nothing is ticked to start with; ticks made earlier
  // are kept if the user goes back to Systems and returns.
  const keys=new Set(r.games.map(g=>g.key)),prev=S.sel||{};
  S.sel={};["fav","col","sav"].forEach(k=>S.sel[k]=new Set([...(prev[k]||[])].filter(x=>keys.has(x))));
  renderExtras(r.warnings);
}
// A game is included if it's ticked in any section it appears in.
function inc(key){return S.sel.fav.has(key)||S.sel.col.has(key)||S.sel.sav.has(key)}
// Games already included on the Systems step: their whole system is ticked, or they were picked there.
function lockReason(g){if(S.inc.has(g.system))return `included with the whole ${g.system} system`;
  const ps=S.pick[g.system];return ps&&ps.has(g.key)?"picked on the Systems step":""}
function chosenGames(){return (S.games||[]).filter(g=>!lockReason(g)&&inc(g.key))}  // games this step adds
function lockedGames(){return (S.games||[]).filter(g=>lockReason(g))}
const GROUPS=[
  {id:"fav",icon:"★",title:"Favourite games",test:g=>g.fav,empty:"No favourites on this drive."},
  {id:"col",icon:"📚",title:"Games in your collections",test:g=>g.cols.length>0,empty:"No collection games on this drive."},
  {id:"sav",icon:"💾",title:"Games with saves",test:g=>g.saves>0||g.srm>0,empty:"No games with saves on this drive."}];
const GNAME={fav:"Favourites",col:"Collections",sav:"Saves"};
function gameRow(x,gid){const lock=lockReason(x);return `<label class="game ${lock?"locked":""}" ${lock?'title="Already included on the Systems step. Change it there."':""}><input type="checkbox" data-g="${gid}" data-k="${esc(x.key)}" ${lock||S.sel[gid].has(x.key)?"checked":""} ${lock?"disabled":""}><span class="gn">${esc(x.name)} <span class="muted small" data-via="${gid}|${esc(x.key)}">${lock?"· "+esc(lock):""}</span></span>${x.fav?'<span class="pill fav">★ favourite</span>':""}${x.cols.map(c=>'<span class="pill">📚 '+esc(c)+'</span>').join("")}${x.saves?'<span class="pill sv">'+pl(x.saves,"save state")+'</span>':(x.srm?'<span class="pill" title="Only an in-game save file (.srm), no save-state screenshot">in-game save only</span>':"")}<span class="muted small">${esc(x.size)}</span></label>`}
function groupCard(G){
  const list=S.games.filter(G.test);
  if(!list.length)return `<div class="card"><h3>${G.icon} ${G.title}</h3><p class="muted">${G.empty}</p></div>`;
  const bySys={};list.forEach(x=>(bySys[x.system]=bySys[x.system]||[]).push(x));
  const systems=Object.keys(bySys);
  let note="";
  if(G.id==="col"){const inc_=S.cols.reduce((a,c)=>a+c.included,0),miss=S.cols.reduce((a,c)=>a+c.missing,0);
    note=miss?pl(miss,"collection game")+" not on the drive":""}
  if(G.id==="sav"&&list.some(x=>!x.saves))note='"In-game save only" means there\'s a save file (.srm) but no save-state screenshot: these are often left over from trying a game.';
  return `<div class="card" data-group="${G.id}"><label class="switch"><input type="checkbox" data-all="${G.id}"><span><b>${G.icon} ${G.title}</b><br><span class="muted small" data-sub="${G.id}"></span></span></label>
    ${note?`<p class="muted small" style="margin:10px 0 0">${esc(note)}</p>`:""}
    ${systems.map(sys=>`<details><summary>${esc(sys)} <span class="muted small" data-syscount="${G.id}|${esc(sys)}"></span>${S.arcade.includes(sys)?" "+arcFlag("⚠ arcade"):""}</summary><div class="games">${bySys[sys].map(x=>gameRow(x,G.id)).join("")}</div></details>`).join("")}</div>`;
}
function refreshGroups(){
  GROUPS.forEach(G=>{const list=(S.games||[]).filter(G.test);if(!list.length)return;const set=S.sel[G.id];
    const ticked=x=>!!lockReason(x)||set.has(x.key);
    const on=list.filter(ticked),locked=list.filter(x=>lockReason(x)).length;const box=$(`#extrasBody [data-all="${G.id}"]`);
    box.checked=on.length===list.length;box.indeterminate=on.length>0&&on.length<list.length;box.disabled=locked===list.length;
    const added=on.filter(x=>!lockReason(x));
    $(`#extrasBody [data-sub="${G.id}"]`).textContent=`${on.length} of ${pl(list.length,"game")} ticked`+(locked?` (${locked} already included from the Systems step)`:"")+` · adding ${gb(added.reduce((a,x)=>a+x.bytes,0))} with artwork`;
    $$(`#extrasBody [data-syscount^="${G.id}|"]`).forEach(el=>{const sys=el.dataset.syscount.slice(G.id.length+1);
      const l=list.filter(x=>x.system===sys);el.textContent=`· ${l.filter(ticked).length} of ${pl(l.length,"game")}`+(S.inc.has(sys)?" · whole system included":"")})});
  $$("#extrasBody [data-k]").forEach(c=>{if(!c.disabled)c.checked=S.sel[c.dataset.g].has(c.dataset.k)});
  // Unticked here but still included through another section: say so
  $$("#extrasBody [data-via]").forEach(el=>{const [gid,key]=[el.dataset.via.slice(0,3),el.dataset.via.slice(4)];
    const g=S.games.find(x=>x.key===key);if(!g||lockReason(g))return;
    const others=GROUPS.filter(G=>G.id!==gid&&S.sel[G.id].has(key)).map(G=>GNAME[G.id]);
    el.textContent=!S.sel[gid].has(key)&&others.length?"· still included via "+others.join(" and "):""});
  const arc=[...new Set(chosenGames().filter(x=>S.arcade.includes(x.system)).map(x=>x.system))];
  S.arcExtras=arc;pins();
  foot();
}
function renderExtras(warnings){
  let h=(warnings||[]).map(w=>`<div class="notice warn">${esc(w)}</div>`).join("");
  if(!S.games.length){$("#extrasBody").innerHTML=h+'<div class="notice ok">No favourites, collection games or games with saves on this drive. Nothing more to add.</div>';foot();return}
  $("#arcWhy").textContent=S.arcadeWarning||"";
  $("#extrasBody").innerHTML=h+'<p class="muted small">Games already included on the Systems step (a whole system, or games you picked there) show ticked and locked: change those on the Systems step. Nothing else is ticked to start with. Each section has its own ticks: the switch at the top selects all or none of that section\'s games, and you can tick or untick any game. A game is included if it\'s ticked in any section, so unticking it in one section doesn\'t remove it from another.</p>'+GROUPS.map(groupCard).join("");
  $$("#extrasBody [data-all]").forEach(c=>c.onchange=()=>{const G=GROUPS.find(g=>g.id===c.dataset.all);
    S.games.filter(G.test).filter(x=>!lockReason(x)).forEach(x=>c.checked?S.sel[G.id].add(x.key):S.sel[G.id].delete(x.key));refreshGroups()});
  $$("#extrasBody [data-k]").forEach(c=>c.onchange=()=>{const set=S.sel[c.dataset.g];c.checked?set.add(c.dataset.k):set.delete(c.dataset.k);refreshGroups()});
  refreshGroups();
}

// ---- shared explorer helpers ----
function crumbs(el,path,go,rootName){
  const parts=path?path.split("/"):[];let h=`<a data-p="">${esc(rootName)}</a>`,acc="";
  parts.forEach(x=>{acc=acc?acc+"/"+x:x;h+=`<span class="sep">›</span><a data-p="${esc(acc)}">${esc(x)}</a>`});
  el.innerHTML=h;el.querySelectorAll("a").forEach(a=>a.onclick=()=>go(a.dataset.p).catch(e=>toast(e.message)));
}
const parentOf=p=>p.includes("/")?p.slice(0,p.lastIndexOf("/")):"";
// Redraw a list without moving the page: the old rows stay (dimmed) until the new ones arrive,
// so the page never collapses to one "Loading…" line (which makes the browser jump to the top).
async function inPlace(body,fn){
  const t=$(body).closest("table"),y=window.scrollY,x=window.scrollX;t.classList.add("busy");
  try{return await fn()}finally{t.classList.remove("busy");window.scrollTo(x,y)}
}
async function pickPaths(mode,title){
  const r=await api("pick_paths",{mode,title});
  if(r.unavailable)return null;          // no native chooser: the page shows a box to type a path
  return r.paths||[];
}

// ---- the Files step ----
async function goFiles(){show("files");S.fq=null;$("#fSearch").value="";await listFiles(S.fpath||"")}
const ICON={in:"✔ going in",out:"✖ left out",partial:"◐ partly",empty:"○ folder only"};
// One row per item: shared by the folder view and search results (which show where each item is).
function fileRows(items,where){
  return items.map((it,i)=>{
    const inner=!it.added&&it.dir&&editedInside(it.path),edited=!it.added&&(it.changed||inner);
    const tags=(it.changed?' <span class="pill chg">changed by you</span>':(inner?' <span class="pill chg">changes inside</span>':""))+(it.added?' <span class="pill sv">added</span>':"")+(it.extra?' <span class="pill pk">picked game</span>':"")+(it.ref?' <span class="pill pk">listed in a gamelist.xml</span>':"")+(it.trimmed?` <span class="pill">${it.path.endsWith(".cfg")?"trimmed to the games in the image":"trimmed game list"}</span>`:"")+(it.empty_collection?' <span class="pill">none of its games are in the image</span>':"");
    const name=it.dir&&!it.added?`<a data-dir="${esc(it.path)}">${esc(it.name)}</a>`:esc(it.name);
    const box=it.added?`<button class="btn small" data-unadd="${it.add_index}" title="Don't add this">✕</button>`:`<input type="checkbox" data-i="${i}" ${it.state==="in"||it.state==="partial"?"checked":""}>`;
    const loc=where&&it.path&&it.path.includes("/")?`<div class="where">in ${esc(parentOf(it.path))}</div>`:"";
    return `<tr class="${it.state}${edited?" edited":""}" data-name="${esc(it.name.toLowerCase())}"><td class="c">${box}</td><td class="nm">${it.dir?"📁":"📄"} ${name}${tags}${it.added?`<div class="muted small">from ${esc(it.src)}</div>`:""}${loc}</td><td class="r">${esc(it.size_h||"")}</td><td class="st ${it.state}"${it.state==="empty"?' title="Only the empty folder is created, so Batocera\'s folder layout stays the same. None of its files go in."':""}>${ICON[it.state]}</td></tr>`}).join("");
}
function bindFileRows(items){
  $$("#fBody input[data-i]").forEach(c=>{const it=items[+c.dataset.i];c.indeterminate=it.state==="partial";c.onchange=()=>toggleFile(it,c.checked)});
  $$("#fBody [data-dir]").forEach(a=>a.onclick=()=>openFolder(a.dataset.dir));
  $$("#fBody [data-unadd]").forEach(b=>b.onclick=()=>{S.adds.splice(+b.dataset.unadd,1);refreshFiles()});
}
function openFolder(p){S.fq=null;$("#fSearch").value="";listFiles(p).catch(e=>toast(e.message))}
function refreshFiles(){inPlace("#fBody",()=>S.fq?searchFiles(S.fq,true):listFiles(S.fpath,true)).catch(e=>toast(e.message))}
async function listFiles(path,again){
  if(!again){$("#fSearchHead").innerHTML="";$("#fBody").innerHTML='<tr><td colspan="4"><span class="spin"></span>Loading…</td></tr>'}
  const r=await api("files_list",Object.assign(payload(),{path}));$("#fSearchHead").innerHTML="";S.fpath=r.path;S.fsum=r.summary;S.fitems=r.items;
  crumbs($("#fCrumbs"),r.path,p=>{S.fq=null;$("#fSearch").value="";return listFiles(p)},"SHARE");
  const up=r.path?`<tr><td class="c"></td><td class="nm">⬆️ <a data-up="1">Up one folder</a></td><td class="r"></td><td></td></tr>`:"";
  $("#fBody").innerHTML=up+(r.items.length?fileRows(r.items,false):'<tr><td colspan="4" class="muted">This folder is empty.</td></tr>');
  bindFileRows(r.items);
  $$("#fBody [data-up]").forEach(a=>a.onclick=()=>openFolder(parentOf(r.path)));
  filterRows("#fBody",$("#fSearch").value);
  foot();updateSize();
}
async function searchFiles(q,again){
  if(!again)$("#fBody").innerHTML='<tr><td colspan="4"><span class="spin"></span>Searching…</td></tr>';
  const r=await api("files_search",Object.assign(payload(),{q}));S.fq=q;
  $("#fSearchHead").innerHTML=`<div class="shead">🔎 ${r.items.length?pl(r.items.length,"result"):"Nothing found"} for “${esc(q)}” across all folders${r.more?" (showing the first 300: type more to narrow it down)":""} <a data-back="1">Back to ${esc(S.fpath||"SHARE")}</a></div>`;
  $("#fSearchHead [data-back]").onclick=()=>openFolder(S.fpath);
  $("#fBody").innerHTML=r.items.length?fileRows(r.items,true):'<tr><td colspan="4" class="muted">No files or folders have that in their name.</td></tr>';
  bindFileRows(r.items);foot();updateSize();
}
// Typing filters the rows in view straight away; Enter (or the button) searches everywhere.
function filterRows(body,q){q=(q||"").trim().toLowerCase();$$(body+" tr[data-name]").forEach(tr=>tr.hidden=!!q&&!tr.dataset.name.includes(q))}
$("#fSearch").oninput=()=>{if(!S.fq)filterRows("#fBody",$("#fSearch").value)};
$("#fSearch").onkeydown=e=>{if(e.key==="Enter")$("#fSearchAll").click();if(e.key==="Escape"&&S.fq)openFolder(S.fpath)};
$("#fSearchAll").onclick=()=>{const q=$("#fSearch").value.trim();if(q.length<2)return toast("Type at least 2 letters to search.","info");searchFiles(q).catch(e=>toast(e.message))};
function editedInside(p){return Object.keys(S.ov).some(k=>k.startsWith(p+"/"))||S.adds.some(a=>a.dest===p||a.dest.startsWith(p+"/"))}
function ancestorOverride(p){let q=p;while(q.includes("/")){q=parentOf(q);if(q in S.ov)return S.ov[q]}return undefined}
function toggleFile(it,val){
  const p=it.path;Object.keys(S.ov).forEach(k=>{if(k.startsWith(p+"/"))delete S.ov[k]});  // the whole folder follows
  const anc=ancestorOverride(p),base=anc===undefined?(it.planned==="empty"?"out":it.planned):(anc?"in":"out");
  if((val&&base==="in")||(!val&&base==="out"))delete S.ov[p];else S.ov[p]=val;  // no change from the plan: no override
  refreshFiles();
}
async function addToPlan(paths){
  const info=await api("paths_info",{paths});let added=0;
  for(const x of info.paths){
    if(!x.exists){toast("Not found: "+x.path);continue}
    if(!x.readable){toast("You don't have permission to read "+x.path);continue}
    if(S.adds.some(a=>a.src===x.path&&a.dest===S.fpath))continue;
    S.adds.push({src:x.path,dest:S.fpath});added++;
  }
  if(added)toast(`Added ${pl(added,"item")} to ${S.fpath||"SHARE"}. They're copied in when the image is built.`,"ok");
  if(S.fq){S.fq=null;$("#fSearch").value="";await listFiles(S.fpath)}else await inPlace("#fBody",()=>listFiles(S.fpath,true));
}
async function filesAdd(mode){const p=await pickPaths(mode,mode==="folder"?"Choose a folder to add":"Choose files to add");
  if(p===null){$("#fType").hidden=false;$("#fTypePath").focus();return}if(p.length)await addToPlan(p)}
$("#fAddFiles").onclick=()=>filesAdd("files").catch(e=>toast(e.message));
$("#fAddFolder").onclick=()=>filesAdd("folder").catch(e=>toast(e.message));
$("#fTypeAdd").onclick=()=>{const v=$("#fTypePath").value.trim();if(v)addToPlan([v]).then(()=>$("#fTypePath").value="").catch(e=>toast(e.message))};
$("#fUndo").onclick=()=>{if(!Object.keys(S.ov).length&&!S.adds.length)return toast("There are no changes to undo.","info");
  if(confirm("Undo all your changes on this page?")){S.ov={};S.adds=[];refreshFiles()}};

// ---- editing an existing image ----
async function goOpenImg(){show("openimg");$("#openBox").hidden=true;$("#imgList").innerHTML='<div class="card"><span class="spin"></span>Looking for images…</div>';
  const r=await api("find_images");
  $("#imgList").innerHTML=r.images.length?`<div class="card"><h3>Images found</h3>${r.images.map(x=>`<div class="place" data-img="${esc(x.path)}"><span style="font-size:24px">${x.ventoy?"🚀":"💿"}</span><div class="grow"><b>${esc(x.name)}</b><div class="muted small">${esc(x.where)} · ${esc(x.folder)}</div></div><span class="muted small">${esc(x.size_h)} · ${new Date(x.mtime*1000).toLocaleDateString()}</span></div>`).join("")}</div>`
    :'<div class="notice info">No images found on your Ventoy drive, home folder, Downloads or Desktop. Choose one below.</div>';
  $$("#imgList [data-img]").forEach(el=>el.onclick=()=>{$$("#imgList .place").forEach(x=>x.classList.remove("sel"));el.classList.add("sel");$("#imgPath").value=el.dataset.img;foot()});
  foot();
}
$("#imgPath").oninput=foot;
$("#imgBrowse").onclick=async()=>{try{const p=await pickPaths("image","Choose a Batocera image");if(p===null)return toast("No file chooser is available: type the path instead.","info");if(p.length){$("#imgPath").value=p[0];foot()}}catch(e){toast(e.message)}};
$("#imgOpenPath").onclick=()=>openImage($("#imgPath").value).catch(e=>toast(e.message));
async function openImage(path){
  path=(path||"").trim();if(!path)return toast("Choose an image first.","info");
  $("#openBox").hidden=false;$("#openText").textContent="Opening…";$("#nextBtn").disabled=true;
  try{await api("open_image",{path});const info=await waitTask(t=>$("#openText").textContent=t.text||"Opening…");
    S.edit={open:true,path:"",sel:new Set(),info,items:[],usb:!!(info.storage&&info.storage.usb)};setVer(info.batocera);$("#eTitle").textContent="Editing "+info.name;
    $("#eSub").innerHTML=`<code>${esc(info.image)}</code> · image file <span id="eImgSize">${esc(info.image_size_h)}</span>. Changes are saved to the image straight away. Click <b>Close image</b> when you're done.`;
    const st=info.storage||{};{const t=S.init.edit_privacy,i=t.indexOf(",");$("#ePrivacy").innerHTML=i>0?`🔒 <b>${esc(t.slice(0,i))}</b>${esc(t.slice(i))}`:"🔒 "+esc(t)}
    $("#eUsbTip").hidden=!st.usb;
    if(st.usb)$("#eUsbTip").innerHTML=`💡 <b>This image is on a USB drive${st.model?" ("+esc(st.model)+")":""}.</b> Pulling out saves or adding a few large games works fine here. For bigger jobs, such as shrinking, growing by a lot, or adding folders with thousands of small files, it can be much quicker to:
      <ol style="margin:6px 0 0;padding-left:20px"><li>Click <b>Close image</b>.</li><li>Copy <code>${esc(info.name)}</code> to your computer yourself, with your file manager. This app doesn't copy it for you. Save it in your Downloads or Desktop folder and it's listed automatically; anywhere else, use <b>Browse…</b> to find it.</li><li>Choose <b>Edit an existing image</b> again (or run this app again later) and open <b>the copy</b>, not the original. Your computer's drive handles lots of small changes far faster than a USB stick.</li><li>When you're done, close it, copy it back over the original on the USB drive, and let the copy finish before unplugging the drive.</li></ol>
      <div style="margin-top:6px">USB sticks are quick at copying one big file, but slow at many small changes. You'll need ${esc(info.image_size_h)} free on your computer; your home folder has ${esc(info.home_free_h||"?")}.</div>`;
    show("edit");await listEdit("");
  }finally{$("#openBox").hidden=true;foot()}
}
function editSpace(info){S.edit.info=info;if(info.image_size_h&&$("#eImgSize"))$("#eImgSize").textContent=info.image_size_h;const used=info.total-info.free;$("#eUsed").style.width=(100*used/Math.max(info.total,1)).toFixed(1)+"%";
  $("#eSpace").innerHTML=`<b>${esc(info.free_h)}</b> free of ${esc(info.total_h)} in the image's SHARE partition. Files you add must fit in the free space.`;foot()}
function editRows(items,base,where){
  return items.map((it,i)=>{const path=it.path||(base?base+"/":"")+it.name;
    return `<tr data-name="${esc(it.name.toLowerCase())}"><td class="c"><input type="checkbox" data-p="${esc(path)}" ${S.edit.sel.has(path)?"checked":""}></td><td class="nm">${it.dir?"📁":(it.link?"🔗":"📄")} ${it.dir?`<a data-dir="${esc(path)}">${esc(it.name)}</a>`:esc(it.name)}${where&&path.includes("/")?`<div class="where">in ${esc(parentOf(path))}</div>`:""}</td>
    <td class="r">${it.dir?(it.count==null?"":pl(it.count,"item")):esc(it.size_h)}</td><td class="r small">${new Date(it.mtime*1000).toLocaleDateString()}</td></tr>`}).join("")}
function bindEditRows(){
  $$("#eBody input[data-p]").forEach(c=>c.onchange=()=>{c.checked?S.edit.sel.add(c.dataset.p):S.edit.sel.delete(c.dataset.p);editSel()});
  $$("#eBody [data-dir]").forEach(a=>a.onclick=()=>openEditFolder(a.dataset.dir));
}
function openEditFolder(p){S.edit.q=null;$("#eSearch").value="";listEdit(p).catch(e=>toast(e.message))}
function refreshEdit(){return inPlace("#eBody",()=>S.edit.q?searchEdit(S.edit.q,true):listEdit(S.edit.path))}
async function listEdit(path){
  const r=await api("edit_list",{path});S.edit.path=r.path;S.edit.q=null;S.edit.sel=new Set();editSpace(r.info);
  S.edit.items=r.items.map(it=>Object.assign({},it,{path:(r.path?r.path+"/":"")+it.name}));
  $("#eSearchHead").innerHTML="";
  crumbs($("#eCrumbs"),r.path,p=>{$("#eSearch").value="";return listEdit(p)},"SHARE");
  const up=r.path?`<tr><td class="c"></td><td class="nm">⬆️ <a data-up="1">Up one folder</a></td><td class="r"></td><td></td></tr>`:"";
  $("#eBody").innerHTML=up+(r.items.length?editRows(r.items,r.path,false):'<tr><td colspan="4" class="muted">This folder is empty.</td></tr>');
  bindEditRows();
  $$("#eBody [data-up]").forEach(a=>a.onclick=()=>openEditFolder(parentOf(r.path)));
  filterRows("#eBody",$("#eSearch").value);
  $("#eAll").checked=false;editSel();
}
async function searchEdit(q,again){
  if(!again)$("#eBody").innerHTML='<tr><td colspan="4"><span class="spin"></span>Searching…</td></tr>';
  const r=await api("edit_search",{q});S.edit.q=q;S.edit.sel=new Set();S.edit.items=r.items;
  $("#eSearchHead").innerHTML=`<div class="shead">🔎 ${r.items.length?pl(r.items.length,"result"):"Nothing found"} for “${esc(q)}” in the whole image${r.more?" (showing the first 300: type more to narrow it down)":""} <a data-back="1">Back to ${esc(S.edit.path||"SHARE")}</a></div>`;
  $("#eSearchHead [data-back]").onclick=()=>openEditFolder(S.edit.path);
  $("#eBody").innerHTML=r.items.length?editRows(r.items,"",true):'<tr><td colspan="4" class="muted">No files or folders have that in their name.</td></tr>';
  bindEditRows();$("#eAll").checked=false;editSel();
}
$("#eSearch").oninput=()=>{if(!S.edit.q)filterRows("#eBody",$("#eSearch").value)};
$("#eSearch").onkeydown=e=>{if(e.key==="Enter")$("#eSearchAll").click();if(e.key==="Escape"&&S.edit.q)openEditFolder(S.edit.path)};
$("#eSearchAll").onclick=()=>{const q=$("#eSearch").value.trim();if(q.length<2)return toast("Type at least 2 letters to search.","info");searchEdit(q).catch(e=>toast(e.message))};
function visibleEditPaths(){return $$("#eBody tr:not([hidden]) input[data-p]").map(c=>c.dataset.p)}
function editSel(){const n=S.edit.sel.size,vis=visibleEditPaths();$("#eSel").textContent=n?`${pl(n,"item")} selected`:"Select all";
  $("#eExtract").disabled=!n;$("#eDelete").disabled=!n;$("#eAll").checked=n>0&&vis.length>0&&vis.every(p=>S.edit.sel.has(p))}
$("#eAll").onchange=()=>{const on=$("#eAll").checked;visibleEditPaths().forEach(p=>on?S.edit.sel.add(p):S.edit.sel.delete(p));
  $$("#eBody input[data-p]").forEach(c=>c.checked=S.edit.sel.has(c.dataset.p));editSel()};
const selPaths=()=>[...S.edit.sel];

// ---- a question with several answers (a promise of the chosen value; null if dismissed) ----
function ask(title,html,buttons,focus){return new Promise(res=>{
  $("#askTitle").textContent=title;$("#askBody").innerHTML=html;
  $("#askBtns").innerHTML=buttons.map((b,i)=>`<button class="btn ${b.cls||""}" data-a="${i}">${esc(b.label)}</button>`).join("");
  const done=v=>{$("#askModal").hidden=true;document.removeEventListener("keydown",esc_);res(v)};
  const esc_=e=>{if(e.key==="Escape")done(null)};document.addEventListener("keydown",esc_);
  $$("#askBtns [data-a]").forEach(b=>b.onclick=()=>done(buttons[+b.dataset.a].value));
  $("#askModal").hidden=false;const bs=$$("#askBtns button"),f=focus==null?bs[bs.length-1]:bs[focus];if(f)f.focus();
})}
// Before the drive is read: the privacy warning (once per session), then the password, once.
async function privacyOk(){
  if(S.privacyOk)return true;const p=S.init.privacy;
  const v=await ask("⚠️ "+p.title,`<div class="notice bad" style="margin:0"><p style="margin:0 0 8px">${esc(p.text[0])}</p>
    <ul style="margin:0 0 10px">${p.points.map(x=>`<li>${esc(x)}</li>`).join("")}</ul>
    <p style="margin:0 0 8px"><b>${esc(p.text[1])}</b></p><p style="margin:0 0 8px">${esc(p.text[2])}</p><p style="margin:0">${esc(p.text[3])}</p></div>`,
    [{label:"Cancel",value:false},{label:"I understand, continue",value:true,cls:"danger"}],0);
  if(v)S.privacyOk=true;return !!v;
}
async function authorise(){
  if(S.init.authed)return true;
  $("#askTitle").textContent="🔑 Your password is needed";
  $("#askBody").innerHTML=`<p>${esc(S.init.auth_text)}</p><p class="small muted"><span class="spin"></span>Waiting for your password…</p>`;
  $("#askBtns").innerHTML="";$("#askModal").hidden=false;
  try{await api("session");S.init.authed=true;return true}
  catch(e){toast(e.message);return false}
  finally{$("#askModal").hidden=true}
}

// ---- saves: back up, and offer a backup before anything that could lose them ----
async function backupDest(){if(!S.bkDest){try{S.bkDest=(await api("backup_default")).path}catch(e){S.bkDest="~/Batocera save backups"}}return S.bkDest}
async function backupSaves(dest){
  const r=await editCopy("edit_backup",{dest},"Backing up saves…");S.edit.backedUp=true;S.bkDest=dest;
  toast(`Saves backed up: ${r.files.toLocaleString()} files in ${r.path} (${r.size_h}).`,"ok");return r;
}
// Before shrinking or deleting saves: back up first, carry on without, or cancel. True = go ahead.
async function offerBackup(what,risk){
  if(S.edit.backedUp)  // backed up already this session: still ask before going ahead
    return !!(await ask(what+"?",`<p>${risk}</p><p class="small muted">Your saves were backed up earlier in this session, to <code>${esc(S.bkDest||"")}</code>.</p>`,
      [{label:"Cancel",value:null},{label:what,value:true,cls:"danger"}]));
  const dest=await backupDest();
  const v=await ask("Back up your saves first?",`<p>${risk}</p><p>A backup of the image's saves (a zip, checked after it's made) would go in <code>${esc(dest)}</code>.</p>`,
    [{label:"Cancel",value:null},{label:what+" without a backup",value:"skip",cls:"danger"},{label:"Back up, then "+what.toLowerCase(),value:"backup",cls:"primary"}]);
  if(!v)return false;
  if(v==="backup"){try{await backupSaves(dest)}catch(e){toast("The backup didn't finish, so nothing else was done: "+e.message);return false}}
  return true;
}
function openPanel(id){["rsBox","bkBox","syBox"].forEach(x=>{if(x!==id)$("#"+x).hidden=true});const b=$("#"+id);b.hidden=!b.hidden;return !b.hidden}
$("#eBackup").onclick=async()=>{if(!openPanel("bkBox"))return;$("#bkDest").value=await backupDest()};
$("#bkCancel").onclick=()=>$("#bkBox").hidden=true;
$("#bkBrowse").onclick=async()=>{try{const p=await pickPaths("folder","Choose where to keep the backup");if(p===null)return toast("No folder chooser is available: type the folder instead.","info");if(p.length)$("#bkDest").value=p[0]}catch(e){toast(e.message)}};
$("#bkGo").onclick=async()=>{const d=$("#bkDest").value.trim();if(!d)return toast("Choose a folder for the backup.","info");$("#bkBox").hidden=true;
  try{const r=await backupSaves(d);api("open_folder",{path:r.folder})}catch(e){toast(e.message)}};

// ---- sync saves with a Batocera drive ----
$("#eSync").onclick=async()=>{if(!openPanel("syBox"))return;$("#syPlan").innerHTML="";S.sy={pick:null};await loadSyncDrives().catch(e=>toast(e.message))};
$("#syCancel").onclick=()=>$("#syBox").hidden=true;
async function loadSyncDrives(){
  const r=await api("sync_drives");S.sy.drives=r.drives;S.sy.dest=S.bkDest||r.default_dest;S.sy.pick=null;
  $("#syDrives").innerHTML=r.drives.length?r.drives.map((d,i)=>`<div class="place" data-sy="${i}"><span style="font-size:22px">💾</span><div class="grow"><b>${esc(d.label)}</b><div class="muted small">${esc(d.detail)}</div></div></div>`).join("")
    :'<div class="notice info small">No Batocera drive found. Plug it in, or type or browse to its SHARE folder below. <button class="btn small" id="syRescan">Check again</button></div>';
  $$("#syDrives [data-sy]").forEach(el=>el.onclick=()=>{$$("#syDrives .place").forEach(x=>x.classList.remove("sel"));el.classList.add("sel");
    const d=S.sy.drives[+el.dataset.sy];S.sy.pick={dev:d.dev};S.sy.label=d.label;$("#syPath").value="";$("#syPlan").innerHTML=""});
  if(r.drives.length===1)$("#syDrives [data-sy]").click();
  const rs=$("#syRescan");if(rs)rs.onclick=()=>loadSyncDrives().catch(e=>toast(e.message));
}
$("#syPath").oninput=()=>{S.sy.pick=null;$$("#syDrives .place").forEach(x=>x.classList.remove("sel"));$("#syPlan").innerHTML=""};
$("#syBrowse").onclick=async()=>{try{const p=await pickPaths("folder","Choose your Batocera drive's SHARE folder");if(p===null)return toast("No folder chooser is available: type the folder instead.","info");
  if(p.length){$("#syPath").value=p[0];$("#syPath").dispatchEvent(new Event("input"))}}catch(e){toast(e.message)}};
$("#syCompare").onclick=async()=>{
  const path=$("#syPath").value.trim(),spec=S.sy.pick||(path?{path}:null);
  if(!spec)return toast("Choose your Batocera drive, or type its SHARE folder.","info");
  S.sy.spec=spec;S.sy.label=S.sy.pick?S.sy.label:path;
  $("#syPlan").innerHTML='<p class="small"><span class="spin"></span>Comparing saves… (you may be asked for your password to open the drive)</p>';
  try{S.sy.pv=await api("edit_sync_preview",{drive:spec});renderSyncPlan()}catch(e){$("#syPlan").innerHTML=`<div class="notice bad small">${esc(e.message)}</div>`}
};
const when=t=>t?new Date(t*1000).toLocaleString([], {dateStyle:"medium",timeStyle:"short"}):"?";
function renderSyncPlan(){
  const pv=S.sy.pv,td=pv.to_drive,ti=pv.to_image;
  if(!td.files&&!ti.files){$("#syPlan").innerHTML=`<div class="notice ok small" style="margin-top:12px">Already in sync: the image and the drive have the same saves (image ${esc(pv.image_saves_h)}, drive ${esc(pv.drive_saves_h)}). Nothing to do.</div>`;return}
  const line=(x,from,to)=>x.files?`${pl(x.new,"new save")}${x.replace_count?`, ${x.replace_count} newer replacing an older copy`:""} (${esc(x.bytes_h)})`:"nothing";
  const reps=[...td.replace.map(x=>Object.assign({to:"drive"},x)),...ti.replace.map(x=>Object.assign({to:"image"},x))];
  const repTotal=td.replace_count+ti.replace_count;
  $("#syPlan").innerHTML=`<div style="margin-top:14px">
    <table class="sytable"><tr><td>Image → drive</td><td>${line(td)}</td></tr><tr><td>Drive → image</td><td>${line(ti)}</td></tr></table>
    ${repTotal?`<details style="margin-top:8px"><summary class="small">${pl(repTotal,"save")} would be replaced by a newer copy: see which</summary>
      <table class="sytable">${reps.map(x=>`<tr><td><code>${esc(x.path)}</code></td><td class="small muted">${x.to==="drive"?"drive":"image"} copy from ${when(x.old_mtime)} → replaced by the ${x.to==="drive"?"image":"drive"}'s from ${when(x.new_mtime)}</td></tr>`).join("")}${repTotal>reps.length?`<tr><td colspan="2" class="muted small">…and ${repTotal-reps.length} more</td></tr>`:""}</table></details>`:""}
    <div class="radios small">
      <label><input type="radio" name="syDir" value="both" checked> <span><b>Both ways</b>: each save's newest copy wins (recommended)</span></label>
      <label><input type="radio" name="syDir" value="to_drive" ${td.files?"":"disabled"}> <span>Only copy from the image to the drive</span></label>
      <label><input type="radio" name="syDir" value="to_image" ${ti.files?"":"disabled"}> <span>Only copy from the drive into the image</span></label></div>
    <label class="chk"><input type="checkbox" id="syBackup" checked><span><b>Back up both saves folders first</b> (recommended)<br><span class="muted small">Zips the image's and the drive's saves (${esc(pv.image_saves_h)} and ${esc(pv.drive_saves_h)}) and checks both zips open, before anything changes.</span></span></label>
    <div class="xtype" style="margin:8px 0 0"><input type="text" id="syDest" value="${esc(S.sy.dest)}"><button class="btn small" id="syDestBrowse">Browse…</button></div>
    <p class="small muted" style="margin:8px 0 0">Whatever you choose, nothing is deleted, and any save that gets replaced is moved into a “Saves sync” folder there first.</p>
    <div class="notice warn small" id="syNoBk" hidden>Without a backup, only the saves that get replaced are kept. If something goes wrong part-way (a power cut, or the drive being unplugged), you could be left with a mix of old and new saves and no complete copy to go back to.</div>
    <p style="margin:12px 0 0"><button class="btn primary" id="syGo">Sync saves</button></p></div>`;
  $("#syBackup").onchange=()=>$("#syNoBk").hidden=$("#syBackup").checked;
  $("#syDestBrowse").onclick=async()=>{try{const p=await pickPaths("folder","Choose where to keep the backup");if(p&&p.length)$("#syDest").value=p[0]}catch(e){toast(e.message)}};
  $("#syGo").onclick=()=>runSync().catch(e=>toast(e.message));
}
async function runSync(){
  const direction=$("input[name=syDir]:checked").value,dest=$("#syDest").value.trim();let backup=$("#syBackup").checked;
  if(!dest)return toast("Choose a folder for the backup.","info");
  if(!backup){const v=await ask("Sync without a backup?","<p>Nothing is deleted, and saves that get replaced are still kept. But without a backup there's no complete copy of either saves folder to go back to if something goes wrong part-way.</p>",
      [{label:"Cancel",value:null},{label:"Sync without a backup",value:"skip",cls:"danger"},{label:"Back up, then sync",value:"backup",cls:"primary"}]);
    if(!v)return;backup=v==="backup";$("#syBackup").checked=backup}
  try{
    const r=await editCopy("edit_sync",{drive:S.sy.spec,direction,backup,dest},"Getting ready to sync…");
    if(backup)S.edit.backedUp=true;S.sy.dest=dest;S.bkDest=dest;
    const kept=r.backups.length||r.replaced;
    $("#syPlan").innerHTML=`<div class="notice ok small" style="margin-top:12px">✔ Synced: ${pl(r.to_drive,"save")} copied to the drive, ${pl(r.to_image,"save")} into the image.${r.replaced?` ${r.replaced} older ${r.replaced===1?"copy was":"copies were"} kept.`:""}
      ${kept?`<br>${r.backups.length?"Backups":"Replaced saves"} are in <code>${esc(r.folder)}</code> <button class="btn small" id="syOpen">Open folder</button>`:""}<br><span class="muted">The drive is safe to unplug once your file manager has finished with it.</span></div>`;
    const o=$("#syOpen");if(o)o.onclick=()=>api("open_folder",{path:r.folder});
    await refreshEdit();
  }catch(e){$("#syPlan").insertAdjacentHTML("afterbegin",`<div class="notice bad small" style="margin-top:12px">${esc(e.message)}</div>`)}
}
async function editCopy(kind,args,label,canStop=true){
  $("#eProg").hidden=false;$("#eStop").hidden=!canStop;$("#eProgText").textContent=label;$("#eBar").className="progress indet";$("#eBar div").style.width="";
  try{await api(kind,args);return await waitTask(t=>{if(!t.progress&&t.text){$("#eProgText").textContent=t.text}if(t.progress){$("#eBar").className="progress";$("#eBar div").style.width=(100*t.progress[0]/Math.max(t.progress[1],1)).toFixed(1)+"%";
      $("#eProgText").textContent=`${label} ${gb(t.progress[0])} of ${gb(t.progress[1])}${speed(t)}`}})}
  finally{$("#eProg").hidden=true}
}
async function editAdd(paths){
  if(!paths.length)return;
  const info=await api("paths_info",{paths});const bad=info.paths.filter(x=>!x.exists||!x.readable);
  if(bad.length)return toast((bad[0].exists?"You don't have permission to read ":"Not found: ")+bad[0].path);
  const r=await editCopy("edit_add",{srcs:paths,dest:S.edit.path},"Copying into the image…");
  toast(`Added ${pl(r.added,"item")} (${gb(r.bytes)}) to ${S.edit.path||"SHARE"}.`,"ok");$("#eSearch").value="";await inPlace("#eBody",()=>listEdit(S.edit.path));
}
async function editAddPick(mode){const p=await pickPaths(mode,mode==="folder"?"Choose a folder to add":"Choose files to add");
  if(p===null){$("#eType").hidden=false;$("#eTypePath").focus();return}await editAdd(p)}
$("#eAddFiles").onclick=()=>editAddPick("files").catch(e=>toast(e.message));
$("#eAddFolder").onclick=()=>editAddPick("folder").catch(e=>toast(e.message));
$("#eTypeAdd").onclick=()=>{const v=$("#eTypePath").value.trim();if(v)editAdd([v]).then(()=>$("#eTypePath").value="").catch(e=>toast(e.message))};
$("#eMkdir").onclick=async()=>{const n=prompt("Name of the new folder:");if(!n)return;
  try{const r=await api("edit_mkdir",{path:S.edit.path,name:n});editSpace(r.info);$("#eSearch").value="";await inPlace("#eBody",()=>listEdit(S.edit.path))}catch(e){toast(e.message)}};
$("#eDelete").onclick=async()=>{const ps=selPaths();
  const list=`<ul class="small">${ps.slice(0,8).map(p=>`<li><code>${esc(p)}</code></li>`).join("")}${ps.length>8?`<li>…and ${ps.length-8} more</li>`:""}</ul>`;
  const saves=ps.some(p=>p==="saves"||p.startsWith("saves/"));
  if(saves){if(!await offerBackup("Delete",`You're deleting ${pl(ps.length,"item")} that include saves. Folders are deleted with everything in them, and this can't be undone.${list}`))return}
  else if(!await ask("Delete from the image?",`<p>Folders are deleted with everything in them. This can't be undone.</p>${list}`,[{label:"Cancel",value:null},{label:"Delete",value:true,cls:"danger"}]))return;
  try{const r=await api("edit_delete",{paths:ps});toast(`Deleted ${pl(r.deleted,"item")}.`,"ok");await refreshEdit()}catch(e){toast(e.message)}};
$("#eExtract").onclick=async()=>{try{const ps=selPaths();let dest=await pickPaths("folder","Choose where to save the copies");
  if(dest===null){dest=prompt("No folder chooser is available. Type the folder to copy into:","~");dest=dest?[dest]:[]}
  if(!dest.length)return;
  const r=await editCopy("edit_extract",{paths:ps,dest:dest[0]},"Copying to your computer…");
  toast(`Copied ${pl(r.copied,"item")} (${gb(r.bytes)}) to ${r.dest}.`,"ok");api("open_folder",{path:r.dest})}catch(e){toast(e.message)}};
$("#eStop").onclick=()=>api("edit_cancel").catch(()=>{});
const GIB=1073741824;
$("#eResize").onclick=async()=>{const b=$("#rsBox");if(!b.hidden){b.hidden=true;return}openPanel("rsBox");b.hidden=true;
  try{const i=await api("edit_resize_info");S.edit.rs=i;editSpace(i);
    if(!i.last)return toast("This image can't be resized: its SHARE partition isn't the last one in the image.");
    $("#rsFree").value=Math.max(i.free/GIB,0.5).toFixed(1);b.hidden=false;rsPreview();$("#rsFree").focus()}catch(e){toast(e.message)}};
$("#rsCancel").onclick=()=>$("#rsBox").hidden=true;
$("#rsFree").oninput=()=>rsPreview();
function rsPlan(){const i=S.edit.rs,want=(+$("#rsFree").value||0)*GIB,diff=want-i.free;return{i,want,diff,size:i.image_size+diff}}
function rsPreview(){
  const {i,want,diff,size}=rsPlan();let msg,ok=true;
  if(want<0.5*GIB){msg='<span style="color:var(--warn)">Keep at least 0.5 GB free, or Batocera may not be able to start.</span>';ok=false}
  else if(Math.abs(diff)<32*1048576){msg="That's about what it has now.";ok=false}
  else if(diff>0){msg=`The image file grows from <b>${gb(i.image_size)}</b> to about <b>${gb(size)}</b>. That needs ${gb(diff)} more on the drive holding it, which has <b>${esc(i.host_free_h)}</b> free.`;
    if(diff+64*1048576>i.host_free){msg+=' <span style="color:var(--bad)">There isn\'t enough room there.</span>';ok=false}}
  else msg=`The image file shrinks from <b>${gb(i.image_size)}</b> to about <b>${gb(size)}</b>, giving <b>${gb(-diff)}</b> back to your drive.`;
  if(ok&&S.edit.usb&&(diff<0||diff>GIB))msg+=`<br><span class="muted">This image is on a USB drive, so this could take a while${diff<0?": shrinking moves data around inside it":": the new space is written out in full"}. It may be quicker to close it, copy the image to your computer yourself, open and resize the copy here, then copy it back (see the tip at the top of this page).</span>`;
  $("#rsPreview").innerHTML=msg;$("#rsWarn").hidden=!(diff<0&&want>=0.5*GIB);$("#rsGo").disabled=!ok;
  $("#rsGo").textContent=diff<0?"Shrink":"Grow";
}
$("#rsGo").onclick=async()=>{const {want,diff,size}=rsPlan();
  if(diff<0){if(!await offerBackup("Shrink",`Shrinking moves data around inside the image to make it about ${gb(size)} with ${gb(want)} free. It's normally safe, but a power cut or the drive being unplugged part-way through could damage the image.`))return}
  else if(!confirm(`Grow the image to about ${gb(size)}, with ${gb(want)} free inside?`))return;
  $("#rsBox").hidden=true;
  try{const r=await editCopy("edit_resize",{free_gb:+$("#rsFree").value},"Getting ready to resize…",false);
    toast(r.unchanged?"The image was already about that size, so nothing changed.":`The image is now ${r.new_h} (was ${r.old_h}), with ${r.info.free_h} free inside.${r.limited?" It couldn't go any smaller than that.":""}`,"ok");
    await refreshEdit()}
  catch(e){toast(e.message);refreshEdit().catch(()=>{})}};
async function closeImage(){
  $("#nextBtn").disabled=true;toast("Saving changes and checking the image…","info");
  try{await api("close_image");const r=await waitTask();S.edit.open=false;
    setFlow("build");show("welcome");setVer(null);
    toast(r.fsck===false?"The image was closed, but its check reported problems: "+(r.fsck_text||""):"The image was closed and checked. It's ready to boot.",r.fsck===false?"warn":"ok")}
  catch(e){toast(e.message);foot()}
}
window.addEventListener("beforeunload",e=>{if(S.edit.open||S.building){e.preventDefault();e.returnValue=""}});

// ---- space ----
let estTimer=null;
function placesSig(r){return JSON.stringify([r.places.map(p=>p.folder)])}
function renderPlaces(places){
  S.places=places;if(places.some(p=>p.ventoy))$("#folderNote").innerHTML="";  // "plug it in" is answered: it's at the top of the list
  $("#placeList").innerHTML=places.map((p,i)=>`<div class="place" data-f="${esc(p.folder)}"><span style="font-size:24px">${p.ventoy?"🚀":"📁"}</span><div class="grow"><b>${esc(p.label)}</b>${p.ventoy?' <span class="pill fav">recommended</span>':""}<div class="muted small">${esc(p.folder)}</div></div><span class="muted small">${esc(p.free_h)} free</span></div>`).join("");
  $$(".place").forEach(el=>el.onclick=()=>{$("#folder").value=el.dataset.f;$("#folderNote").innerHTML="";markPlace();requestEstimate()});
  markPlace();
}
async function goSpace(){
  show("space");const r=await api("drives_now");S.placesSig=placesSig(r);renderPlaces(r.places);
  let rem="";if(S.remSpace){const m=S.remSpace;S.remSpace=null;rem=m.folder||"";if(m.name)$("#fname").value=m.name;if(m.spare)$("#spare").value=m.spare}
  if(rem||!$("#folder").value){  // last time's folder if it's there now, else a Ventoy drive, else ~/Ventoy
    const d=await api("default_folder",{remembered:rem});$("#folder").value=d.folder;
    $("#folderNote").innerHTML=d.note?`<p class="small muted">ℹ️ ${esc(d.note)}</p>`:"";}
  markPlace();await requestEstimate(true);$("#spaceRecheck").onclick=spaceRecheck;
}
// "Refresh": drives and free space looked at afresh, as when the page opens (the folder stays as it is).
async function spaceRecheck(){
  const b=$("#spaceRecheck");b.disabled=true;b.textContent="🔄 Refreshing…";
  try{const r=await api("drives_now");S.placesSig=placesSig(r);renderPlaces(r.places);await requestEstimate();
    const e=S.est||{};toast(e.dest?`${e.dest.free_h} free at ${e.dest.folder}.`:e.dest_wait?"That drive still isn't connected.":"Checked.",e.fits?"ok":"info")}
  catch(e){toast(e.message)}
  finally{b.disabled=false;b.textContent="🔄 Refresh"}
}
// Plugging in (or removing) a drive while on this step updates it: no need to go back.
async function recheckDrives(){
  if(S.page!=="space"){clearInterval(S.driveTimer);return}
  try{const r=await api("drives_now"),sig=placesSig(r),changed=sig!==S.placesSig;
    S.placesSig=sig;renderPlaces(r.places);  // keeps each place's free space current
    // a drive came or went, or the chosen place is waiting for its drive or for space to be freed
    if(changed||(S.est&&(S.est.dest_wait||(S.est.dest&&!S.est.fits))))await requestEstimate();
  }catch(e){}
}
function markPlace(){$$(".place").forEach(el=>el.classList.toggle("sel",el.dataset.f===$("#folder").value))}
["#folder","#fname","#spare"].forEach(s=>$(s).oninput=()=>{markPlace();clearTimeout(estTimer);estTimer=setTimeout(()=>requestEstimate().catch(e=>toast(e.message)),350)});
$("#useRec").onclick=()=>{if(S.est){$("#spare").value=S.est.rec;requestEstimate()}};
function payload(){return{overrides:S.ov,adds:S.adds,selected:selected(),picks:picks(),games:chosenGames().map(g=>g.key),folder:$("#folder").value,name:$("#fname").value,spare:+$("#spare").value||0,overwrite:S.overwrite,write:S.writeMode||"direct"}}
async function requestEstimate(first){
  if(first&&!$("#spare").value){const e0=await api("estimate",Object.assign(payload(),{spare:1}));$("#spare").value=e0.rec}
  const e=await api("estimate",payload());S.est=e;
  $("#recPill").textContent="Recommended: "+e.rec+" GB";
  const adv=[`Recommended ${e.rec} GB, rounded up from:<table class="sytable" style="margin-top:4px">${e.rec_parts.map(x=>`<tr><td>${esc(x[0])}</td><td class="r" style="white-space:nowrap">${esc(x[1])}</td></tr>`).join("")}</table>`,
    "It's based on what this image needs, not on how big its games are: games don't grow, saves and caches do.",
    "Not going to update Batocera from inside the image? You can leave out the update room, and update by building a new image instead.",
    "Smaller saves drive space, but once it's full new saves can fail without warning.","Too much? You can shrink it later the same way, and get the space back on your drive."];
  if(e.dest&&/exfat|ntfs|fuseblk/.test(e.dest.fstype))adv.push("On exFAT or NTFS (like a Ventoy drive) the free space uses real disk space straight away.");
  $("#advice").innerHTML=adv.map(a=>`<li>${a}</li>`).join("");
  if(+$("#spare").value<2)$("#advice").insertAdjacentHTML("afterbegin",'<li style="color:var(--warn)">Under 2 GB leaves very little room for saves.</li>');
  $("#breakdown").innerHTML=e.rows.map(r=>`<tr><td>${esc(r[0])}</td><td>${esc(r[1])}</td></tr>`).join("")+`<tr class="total"><td>Total image size</td><td>${esc(e.size_h)}</td></tr>`;
  renderWrite(e);renderDest(e);
}
// Where it's saved, whether it fits, and an existing image of the same name. The existing image's space counts
// only when it's being replaced. S.replaceFit remembers a fit that depended on replacing it, so the page can say
// so if that changes (Replace it unticked, or another name or folder chosen).
function renderDest(e){
  let m="";
  if(e.dest_wait)m=`<div class="notice info">🔌 ${esc(e.dest_wait)}</div>`;
  else if(e.dest_error)m=`<div class="notice bad">${esc(e.dest_error)}</div>`;
  else{
    const d=e.dest,rep=d.exists&&S.overwrite,was=S.replaceFit;
    e.fits=rep?e.fits_replace:e.fits_keep;
    m=`<p class="small muted">Saving as <code>${esc(d.path)}</code> · ${esc(d.free_h)} free${rep&&d.old_bytes?` <b>+ ${esc(d.old_h)}</b> freed by replacing ${esc(d.name)}`:""} · ${esc(d.fstype)}${d.create?` · the folder <code>${esc(d.folder)}</code> will be created`:""}</p>`;
    const earlier=was?`Earlier it fitted only because it was going to replace <code>${esc(was.path)}</code>, which frees ${esc(was.old_h)}. `:"";
    // the ways to make it fit, always ending with freeing space on the drive (noticed by itself, or 🔄 Refresh)
    const fix=(...first)=>`<div style="margin-top:6px"><b>To make it fit:</b><ul style="margin:4px 0 0;padding-left:20px">${first.concat(["choose less free space below","choose another location",
      `free up space on the drive, for example by deleting files you no longer need. The page notices by itself, or press <b>🔄 Refresh</b>`]).map(x=>`<li>${x}</li>`).join("")}</ul></div>`;
    if(rep){
      if(!e.fits)m+=`<div class="notice bad"><b>Not enough free space there</b> for a ${esc(e.size_h)} image, even counting the ${esc(d.old_h)} freed by replacing ${esc(d.name)}: about ${esc(e.short_replace_h)} more is needed.${fix()}</div>`;
      else if(!e.fits_keep){S.replaceFit={path:d.path,old_h:d.old_h};
        m+=`<div class="notice info">✔ It fits because the existing ${esc(d.name)} (${esc(d.old_h)}) is replaced. There isn't room for both, so if you change the name or folder, or untick <b>Replace it</b>, it won't fit any more.</div>`}
      else S.replaceFit=null;
    }else if(d.exists){  // same name as an existing image, not ticked yet
      if(!e.fits_keep&&e.fits_replace)m+=`<div class="notice bad"><b>Not enough free space for a new ${esc(e.size_h)} image here</b> without replacing ${esc(d.name)}: about ${esc(e.short_keep_h)} more is needed. ${was&&was.path===d.path?earlier:""}${fix(`tick <b>Replace it</b> below, which frees ${esc(d.old_h)}`)}</div>`;
      else if(!e.fits_replace)m+=`<div class="notice bad"><b>Not enough free space there</b> for a ${esc(e.size_h)} image, even if you replace ${esc(d.name)} (${esc(d.old_h)}): about ${esc(e.short_replace_h)} more is needed.${fix()}</div>`;
    }else if(!e.fits){
      m+=`<div class="notice bad"><b>Not enough free space there</b> for a ${esc(e.size_h)} image: about ${esc(e.short_keep_h)} more is needed. ${was?earlier+(was.path===d.path?"That image isn't there any more, so nothing is freed. ":`<code>${esc(d.name)}</code> in <code>${esc(d.folder)}</code> is a new file, so nothing is freed. `):""}${was&&was.path!==d.path?fix(`go back to <code>${esc(was.path.split("/").pop())}</code> to replace that image`):fix()}</div>`;
    }else S.replaceFit=null;
  }
  $("#destMsg").innerHTML=m;
  const d=e.dest;
  if(d&&d.exists){
    const note=(e.replace_notes||{})[e.write&&e.write.removable&&S.writeMode==="local"?"local":"direct"]||"";
    $("#overwriteBox").innerHTML=`<div class="notice warn"><label class="chk"><input type="checkbox" id="ovr" ${S.overwrite?"checked":""}><span><b>${esc(d.path)} already exists. Replace it?</b> <span class="small">(${esc(d.old_h)} on the drive)</span><br><span class="small">${esc(note)}</span></span></label></div>`;
    $("#ovr").onchange=()=>{S.overwrite=$("#ovr").checked;  // the message above may change height: keep the box where it is
      const before=$("#overwriteBox").getBoundingClientRect().top;renderDest(S.est);
      const d=$("#overwriteBox").getBoundingClientRect().top-before;if(d)window.scrollBy(0,d)};
  }else $("#overwriteBox").innerHTML="";
  foot();
}

function renderWrite(e){
  const w=e.write;if(!w||!w.removable){$("#writeBox").innerHTML="";return}
  const L=w.local||{ok:false};  // the recommendation applies until the user picks one themselves
  if(!S.writeChosen||(S.writeMode==="local"&&!L.ok))S.writeMode=L.ok?"local":"direct";
  const exfat=/exfat|vfat|fat/.test(w.fstype||"");
  $("#writeBox").innerHTML=`<div class="card"><h3>How to write it to the ${w.ventoy?"Ventoy drive":"USB drive"}</h3>
    <label class="chk${L.ok?"":" off"}"><input type="radio" name="wmode" value="local" ${S.writeMode==="local"?"checked":""} ${L.ok?"":"disabled"}><span><b>Build on this computer, then copy it to the drive</b>${L.ok?" (recommended)":""}<br>
      <span class="muted small">Building writes thousands of small files, which USB drives handle slowly${exfat?", and this drive's "+esc(w.fstype)+" format has to write out the image's empty space as well":""}. Building here and copying one finished file is usually much quicker, and the drive is only written to once the image is complete. If the copy fails, the finished image stays on this computer so you can try again.
      ${L.ok?`Needs about ${esc(L.need_h)} free on this computer (${esc(L.free_h)} free); it's removed once copied.`:`<b>Not enough space on this computer</b>: about ${esc(L.need_h)} is needed, ${esc(L.free_h)} is free.`}</span></span></label>
    <label class="chk" style="margin-top:10px"><input type="radio" name="wmode" value="direct" ${S.writeMode==="direct"?"checked":""}><span><b>Build directly on the drive</b><br>
      <span class="muted small">Needs no space on this computer, but is usually slower on a USB drive.${exfat?" The empty space for saves is written first, with its own progress bar.":""} If the build fails or is stopped, the unfinished image is removed from the drive.</span></span></label></div>`;
  $$('#writeBox input[name="wmode"]').forEach(r=>r.onchange=()=>{S.writeMode=r.value;S.writeChosen=true;if(S.est)renderDest(S.est)});
}
// ---- review / build ----
function goReview(){
  const e=S.est,sel=selected(),g=chosenGames();
  $("#buildTitle").textContent="Ready to build";$("#reviewCard").hidden=false;$("#progressCard").hidden=true;S.failed=false;
  $("#reviewCard").innerHTML=`<table class="break">
    <tr><td>From</td><td>${esc(S.scan.label)}${S.scan.batocera?" · Batocera "+esc(S.scan.batocera):""}</td></tr><tr><td>To</td><td>${esc(e.dest.path)}</td></tr>
    <tr><td>Systems</td><td>${sel.length} of ${S.sysList.length}${sel.length&&sel.length<=8?" ("+esc(sel.join(", "))+")":""}</td></tr>
    ${pickTotal()?`<tr><td>Games picked from other systems</td><td>${pl(pickTotal(),"game")} from ${esc(Object.keys(picks()).join(", "))}${arcadeNow().length?" "+arcFlag("⚠ arcade: check they start"):""}</td></tr>`:""}
    <tr><td>Favourites, collections and saved games</td><td>${g.length?pl(g.length,"game"):"none"}${g.some(x=>S.arcade.includes(x.system))?" "+arcFlag("⚠ includes arcade games: check they start"):""}</td></tr>
    ${e.collections&&e.collections.total?`<tr><td>Collections</td><td>${e.collections.total-e.collections.dropped} of ${e.collections.total} (only the games in the image)${e.collections.dropped?`: ${e.collections.dropped} left out because none of their games are included`:""}</td></tr>`:""}
    <tr><td>Free space</td><td>${esc($("#spare").value)} GB</td></tr>
    ${e.write&&e.write.removable?`<tr><td>How it's written</td><td>${S.writeMode==="local"?"Built on this computer, then copied to the drive":"Directly on the drive"}</td></tr>`:""}
    ${e.dest&&e.dest.exists&&S.overwrite?`<tr><td>Replaces</td><td><code>${esc(e.dest.name)}</code> (${esc(e.dest.old_h)})<div class="small muted">${esc((e.replace_notes||{})[e.write&&e.write.removable&&S.writeMode==="local"?"local":"direct"]||"")}</div></td></tr>`:""}
    <tr class="total"><td>Image size</td><td>${esc(e.size_h)}</td></tr></table>
    ${(e.problems||[]).length?`<div class="notice warn" style="margin-top:14px"><b>⚠ ${pl(e.problems.length,"thing")} to know before building</b><br><span class="small">You can still build: everything else is copied, and these are listed again when it finishes.</span>
      <details style="background:transparent;margin:8px 0 0"><summary>Show ${e.problems.length===1?"it":"them"}</summary><ul class="issues">${e.problems.map(x=>`<li><span class="lv">${x.level==="error"?"✖":"⚠"}</span>${esc(x.text)}</li>`).join("")}</ul></details></div>`:""}
    <label class="chk" style="margin-top:14px"><input type="checkbox" id="verifyChk" ${S.verify?"checked":""}><span><b>Check the copy afterwards</b><br><span class="muted small">Reads every file back from the new image and compares it with your drive. It catches faulty USB sticks, ports or cables, but takes about as long again as the copy.</span></span></label>`;
  $("#verifyChk").onchange=()=>S.verify=$("#verifyChk").checked;
  show("review");
}
const STAGES=["Preparing the Batocera drive","Copying the BATOCERA system partition into the image file","Creating the SHARE partition inside the image file","Copying games, saves and settings","Checking the new image"];
async function reviewAction(){
  if(S.building){await api("cancel");$("#ptext").textContent="Stopping and cleaning up…";return}
  S.building=true;S.failed=false;S.copyFailed=false;$("#reviewCard").hidden=true;$("#progressCard").hidden=false;$("#buildTitle").textContent="Building your image";
  $("#buildLead").textContent="Keep this page open. Enter your password when your system asks for it.";
  const fname=(S.est.dest&&S.est.dest.path||"").split("/").pop()||"the image file";
  let stages=STAGES.map(t=>t.replace("the image file",fname));
  if(S.verify)stages=[...stages.slice(0,4),"Checking the copy against your drive",stages[4]];
  if(S.est.write&&S.est.write.removable&&S.writeMode==="local")stages=stages.concat(["Copying the image to the drive"],S.verify?["Checking the image on the drive"]:[]);
  $("#stageList").innerHTML=stages.map(s=>`<li>${s}</li>`).join("");$("#log").innerHTML="";$("#pbar").className="progress indet";foot();
  try{
    const sl=S.sel||{fav:[],col:[],sav:[]};
    await api("build",Object.assign(payload(),{verify:!!S.verify,remember:{selected:selected(),picks:picks(),sel:{fav:[...sl.fav],col:[...sl.col],sav:[...sl.sav]},
      overrides:S.ov,adds:S.adds,spare:+$("#spare").value||0,folder:$("#folder").value,name:$("#fname").value,verify:!!S.verify}}));
    const r=await waitTask(t=>{
      const st=t.stage?t.stage[0]:0;$$("#stageList li").forEach((li,i)=>li.className=i+1<st?"done":(i+1===st?"on":""));
      if(t.progress){$("#pbar").className="progress";$("#pbar div").style.width=(100*t.progress[0]/Math.max(t.progress[1],1)).toFixed(1)+"%";
        $("#ptext").textContent=t.progress[2]?`${t.text||""} · ${Math.round(100*t.progress[0]/Math.max(t.progress[1],1))}%`:`${t.text||""} · ${gb(t.progress[0])} of ${gb(t.progress[1])}${speed(t)}`}else{$("#pbar").className="progress indet";$("#ptext").textContent=t.text||""}
      $("#log").innerHTML=(t.log||[]).map(l=>`<div>${l.level==="ok"?"✔":"⚠"} ${esc(l.text)}</div>`).join("")});
    S.building=false;if(r.copy_failed)return copyFailed(r.copy_failed);showDone(r);
  }catch(e){S.building=false;S.failed=true;$("#buildTitle").textContent="The image wasn't built";$("#buildLead").textContent="";
    $("#ptext").innerHTML=`<div class="notice bad">${esc(e.message)}</div>`;$("#pbar").className="progress";foot()}
}
function showDone(r){
  S.done=r;const rep=r.report||{status:"ok",headline:"",issues:[],sections:[],text:""},v=r.verify;
  $("#doneIcon").textContent=rep.status==="ok"?"🎉":"⚠️";
  $("#doneTitle").textContent=rep.status==="bad"?"Your image was built, with problems":"Your image is ready";
  $("#donePath").innerHTML=`<code>${esc(r.path)}</code> · ${esc(r.size)}`;
  const files=(rep.sections[0]||{items:[]}).items.find(x=>/files \(/.test(x));
  const vline=!v?"":v.bad_count?`<br>✖ ${pl(v.bad_count,"file")} didn't match your drive. The drive, USB stick, port or cable may be faulty: build the image again, ideally using a different USB port or cable, before relying on it.`
    :`<br>✔ Copy checked: all ${v.checked.toLocaleString()} files (${gb(v.bytes)}) match your drive${v.written?` (${v.written===1?"1 trimmed game list or collection made for the image isn't":v.written+" trimmed game lists or collections made for the image aren't"} compared)`:""}.`;
  const byStage={};rep.issues.forEach(x=>(byStage[x.stage]=byStage[x.stage]||[]).push(x));
  const list=rep.issues.length?`<details ${rep.issues.length<=8?"open":""} style="background:transparent;margin-top:10px"><summary>Show ${pl(rep.issues.length,"problem")}${rep.errors&&rep.warns?` (${rep.errors} error${rep.errors===1?"":"s"}, ${pl(rep.warns,"warning")})`:""}</summary>
    <ul class="issues">${Object.entries(byStage).map(([stg,xs])=>xs.slice(0,300).map(x=>`<li><span class="lv">${x.level==="error"?"✖":"⚠"}</span>${esc(x.text)}<br><span class="lv"></span><span class="stg">${esc(stg)}</span>${x.detail?`<pre>${esc(x.detail)}</pre>`:""}</li>`).join("")+(xs.length>300?`<li class="muted">…and ${(xs.length-300).toLocaleString()} more: they're all in the saved report.</li>`:"")).join("")}</ul></details>`:"";
  $("#doneStatus").innerHTML=`<div class="notice ${rep.status==="ok"?"ok":rep.status==="bad"?"bad":"warn"}"><b>${rep.status==="ok"?"✔ ":""}${esc(rep.headline)}</b>
    ${rep.status==="ok"?`<br>${files?esc(files)+". ":""}Nothing was skipped and nothing failed.`:"<br>Everything else was copied. Check the list below: you may want to fix these on your Batocera drive and build again, or add what's missing by editing the image."}${vline}
    ${list}<div class="acts"><button class="btn small" id="saveReport">Save report…</button></div></div>`;
  $("#saveReport").onclick=()=>saveReport(r);
  $("#verifyLater").innerHTML=v?"":`<div class="card"><h3>Check the copy</h3><p class="small">You left <b>Check the copy afterwards</b> unticked, so the copy hasn't been compared with your drive. You can still do it now: it reads every file back from the image and compares it with your Batocera drive, which catches faulty USB sticks, ports or cables. Keep your Batocera drive plugged in. It takes about as long as the copy did.</p>
    <button class="btn small primary" id="verifyNow">Check the copy now</button><div id="vProg" hidden><div class="progress" id="vbar"><div></div></div><p class="small muted" id="vtext"></p><button class="btn small" id="vStop">Stop</button></div></div>`;
  if(!v)$("#verifyNow").onclick=verifyNow;
  const steps=[];if(!r.ventoy)steps.push(`Copy it to your Ventoy drive (needs ${esc(r.size)} free; not a FAT32 partition).`);
  steps.push("<b>Unplug the original Batocera drive</b> before booting the image: both have the same labels, and Batocera could use the wrong one.");
  steps.push("Boot it from Ventoy, make a save, reboot and check the save is still there.");
  steps.push(v?"Your Batocera drive was unmounted, so it's safe to unplug. Keep it until the image works.":"Your Batocera drive was unmounted, so it's safe to unplug (keep it plugged in if you want to check the copy first). Keep it until the image works.");
  $("#nextSteps").innerHTML=steps.map(s=>`<li>${s}</li>`).join("");
  $("#openF").onclick=()=>api("open_folder",{path:r.folder});$("#doneLauncher").hidden=r.launcher;
  $("#splashNote").hidden=!r.splash_note;
  if(r.splash_note){const t=r.splash_note,i=t.indexOf(":");$("#splashNote").innerHTML=i>0?`ℹ️ <b>${esc(t.slice(0,i))}</b>${esc(t.slice(i))}`:"ℹ️ "+esc(t)}
  $("#doneSections").innerHTML=rep.sections.map(sec=>`<h4>${esc(sec.title)}${sec.items.length>1?` <span class="muted small">(${sec.items.length.toLocaleString()})</span>`:""}</h4><ul>${sec.items.slice(0,200).map(i=>`<li>${esc(i)}</li>`).join("")}${sec.items.length>200?`<li class="muted">…and ${(sec.items.length-200).toLocaleString()} more: they're all in the saved report.</li>`:""}</ul>`).join("");
  show("done");
}
// A build made on this computer whose copy to the drive didn't finish: try again, keep it, or delete it.
function copyFailed(c){
  S.failed=true;S.copyFailed=true;$("#buildTitle").textContent=c.cancelled?"Copying to the drive was stopped":"The image was built, but couldn't be copied to the drive";
  $("#buildLead").textContent="";$("#pbar").className="progress";foot();
  $("#ptext").innerHTML=`<div class="notice ${c.cancelled?"warn":"bad"}"><b>${esc(c.text)}</b><br>The finished image is safe on this computer:
    <code>${esc(c.local)}</code> (${esc(c.size_h)}). Nothing unfinished was left on the drive${c.cancelled?"":", and any image already there is unchanged"}.
    <div class="acts"><button class="btn small primary" id="cfRetry">Try copying again</button><button class="btn small" id="cfKeep">Keep it for now</button><button class="btn small danger" id="cfDel">Delete it</button></div></div><div id="cfProg"></div>`;
  $("#cfRetry").onclick=()=>copyLocal(c.local,"#cfProg").then(r=>{if(!r)return;if(r.copy_failed)return copyFailed(r.copy_failed);if(r.report)showDone(r)}).catch(e=>toast(e.message));
  $("#cfKeep").onclick=()=>{$("#ptext").innerHTML=`<div class="notice info">The image stays at <code>${esc(c.local)}</code> (${esc(c.size_h)}). You can copy it to <code>${esc(c.final)}</code> yourself, or start this app again: it reminds you on its welcome page, with buttons to copy or delete it.</div>`};
  $("#cfDel").onclick=async()=>{if(!await ask("Delete the image?",`<p>This deletes <code>${esc(c.local)}</code> (${esc(c.size_h)}) from this computer. You'd need to build it again.</p>`,[{label:"Cancel",value:false},{label:"Delete it",value:true,cls:"danger"}],0))return;
    try{await api("delete_local",{path:c.local});$("#ptext").innerHTML='<div class="notice ok">Deleted. Nothing was left on this computer or the drive.</div>'}catch(e){toast(e.message)}};
}
async function copyLocal(path,box){
  $(box).innerHTML=`<div class="progress indet" id="clBar" style="margin-top:10px"><div></div></div><p class="small muted" id="clText">Starting…</p><button class="btn small" id="clStop">Stop</button>`;
  $("#clStop").onclick=()=>{api("cancel");$("#clText").textContent="Stopping…"};S.building=true;foot();
  try{await api("copy_local",{path});
    return await waitTask(t=>{if(t.progress){$("#clBar").className="progress";$("#clBar div").style.width=(100*t.progress[0]/Math.max(t.progress[1],1)).toFixed(1)+"%";
      $("#clText").textContent=`${t.text||""} · ${gb(t.progress[0])} of ${gb(t.progress[1])}${speed(t)}`}else{$("#clBar").className="progress indet";$("#clText").textContent=t.text||""}})}
  finally{S.building=false;$(box).innerHTML="";foot()}
}
async function showLeftovers(){
  let r;try{r=await api("local_builds")}catch(e){return}
  const bs=r.builds||[];if(!bs.length){$("#leftovers").innerHTML="";return}
  $("#leftovers").innerHTML=bs.map((b,i)=>`<div class="notice warn"><b>${b.complete?"An image built on this computer is still waiting to be copied to its drive":"An unfinished image was left on this computer"}</b><br>
    <code>${esc(b.path)}</code> · ${esc(b.size_h)} image, using ${esc(b.used_h)} on this computer${b.complete?`<br>Meant for <code>${esc(b.final)}</code>${b.final_dir_ok?"":" (that drive isn't connected right now)"}`:". It can't be used: delete it to free the space."}
    <div class="acts">${b.complete?`<button class="btn small primary" data-lcopy="${i}" ${b.final_dir_ok?"":"disabled"}>Copy it to the drive</button>`:""}<button class="btn small danger" data-ldel="${i}">Delete it</button></div><div id="lprog${i}"></div></div>`).join("");
  $$("[data-lcopy]").forEach(btn=>btn.onclick=async()=>{const b=bs[+btn.dataset.lcopy];
    try{const r2=await copyLocal(b.path,"#lprog"+btn.dataset.lcopy);if(r2.copy_failed)toast(r2.copy_failed.text);else toast(`Copied to ${r2.copied||r2.path}.`,"ok")}catch(e){toast(e.message)}showLeftovers()});
  $$("[data-ldel]").forEach(btn=>btn.onclick=async()=>{const b=bs[+btn.dataset.ldel];
    if(!await ask("Delete the image?",`<p>This deletes <code>${esc(b.path)}</code> (${esc(b.size_h)}) from this computer.</p>`,[{label:"Cancel",value:false},{label:"Delete it",value:true,cls:"danger"}],0))return;
    try{await api("delete_local",{path:b.path});toast("Deleted.","ok")}catch(e){toast(e.message)}showLeftovers()});
}
function saveReport(r){
  const name=(r.path.split("/").pop()||"batocera.img").replace(/\.img$/i,"")+"-report.txt";
  const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([r.report.text],{type:"text/plain"}));a.download=name;
  document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},2000);
  toast(`Saved ${name} to your browser's downloads.`,"ok");
}
async function verifyNow(){
  $("#verifyNow").hidden=true;$("#vProg").hidden=false;$("#vbar").className="progress indet";$("#vtext").textContent="Enter your password when your system asks for it.";
  $("#vStop").onclick=()=>{api("cancel");$("#vtext").textContent="Stopping…"};S.building=true;
  try{
    await api("verify_image",{});
    const r=await waitTask(t=>{if(t.progress){$("#vbar").className="progress";$("#vbar div").style.width=(100*t.progress[0]/Math.max(t.progress[1],1)).toFixed(1)+"%";
      $("#vtext").textContent=`${t.text||""} · ${gb(t.progress[0])} of ${gb(t.progress[1])}${speed(t)}`}else{$("#vbar").className="progress indet";$("#vtext").textContent=t.text||""}});
    S.building=false;showDone(r);window.scrollTo(0,0);
  }catch(e){S.building=false;$("#vProg").hidden=true;$("#verifyNow").hidden=false;toast(e.message)}
}
async function closeApp(){try{await api("quit")}catch(e){return toast(e.message)}document.body.innerHTML='<main class="center"><h2>All done</h2><p class="lead">You can close this tab.</p></main>';setTimeout(()=>window.close(),300)}
boot().catch(e=>toast(e.message));
</script>
</body>
</html>
"""


# ======================================================================
# Start-up
# ======================================================================
def main():
    ap = argparse.ArgumentParser(description=APP + ": build a bootable Batocera .img for Ventoy.")
    ap.add_argument("--terminal", "--tui", action="store_true", help="use the text version instead of the browser")
    ap.add_argument("--gui", action="store_true", help="use the browser version")
    ap.add_argument("-o", "--output", help="where to save the image (text version)")
    ap.add_argument("--disk", help="Batocera drive to use, e.g. /dev/sdb (text version)")
    ap.add_argument("--from-image", help="advanced: read from a Batocera .img file (needs root)")
    ap.add_argument("--no-colour", "--no-color", action="store_true", help="plain text output")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--editor", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--session", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--build-now", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--allow-root-gui", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.worker:
        return worker_main()
    if args.editor:
        return editor_main()
    if args.session:
        return session_main()

    display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    root_gui_blocked = os.geteuid() == 0 and not args.allow_root_gui
    if args.terminal:
        use_gui = False
    elif args.gui:
        use_gui = True
    else:
        use_gui = display and not root_gui_blocked
    if use_gui and root_gui_blocked:
        print("The browser version doesn't run as root. Start it without sudo; it asks for your")
        print("password when it needs it. Using the text version instead.")
        use_gui = False
    if use_gui:
        return gui_main(args)
    if not sys.stdin.isatty() and not args.terminal:
        if display and launch_in_terminal():
            return 0
        print("Run this from a terminal, or on a desktop to use the browser version.")
        return 1
    try:
        return tui_main(args)
    except IdleStopped as e:
        print()
        bad(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
