"""Open only completed single files below the configured download root."""

import hashlib
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import quote


def fingerprint(info):
    # Completion identity, not a content checksum. Never send filesystem IDs to clients.
    # Windows Python 3.13 reports creation time as ctime on paths but change
    # time on handles. Use creation time explicitly on both sides of a rename.
    stamp = info.st_birthtime_ns if os.name == 'nt' else info.st_ctime_ns
    fields = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stamp)
    return hashlib.sha256(str(fields).encode('ascii')).hexdigest()


def inspect_file(root, filename):
    path = Path(filename)
    parts = path.relative_to(root).parts
    if not parts or '..' in parts or path.suffix.lower() in {'.part', '.pandl', '.tmp', '.ytdl'}:
        raise ValueError('not a finished file')
    current = root
    for part in ('', *parts):
        if os.name == 'nt' and os.path.isreserved(part):
            raise ValueError('unexpected device')
        current /= part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('unexpected link or device')
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0:
        raise ValueError('not a regular file')
    return info


def identity(root, filename, size):
    try:
        info = inspect_file(root, filename)
        if info.st_size == size:
            return fingerprint(info)
    except (OSError, ValueError):
        pass
    return None


@contextmanager
def open_file(root, filename, expected):
    path = Path(filename)
    if fingerprint(inspect_file(root, path)) != expected:
        raise ValueError('file changed')
    with ExitStack() as stack:
        if os.name == 'nt':
            stream = stack.enter_context(path.open('rb'))
        else:
            # Traverse with pinned, no-follow directory descriptors, even if a
            # directory is replaced between the availability check and the GET.
            directory = None
            for part in (root, *path.relative_to(root).parts[:-1]):
                directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stream = stack.enter_context(os.fdopen(fd, 'rb'))
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or fingerprint(info) != expected
                or fingerprint(inspect_file(root, path)) != expected):
            raise ValueError('file changed')
        yield stream, info.st_size


def attachment(filename):
    name = re.sub(r'[\x00-\x1f\x7f/\\\u202a-\u202e\u2066-\u2069]', '_', Path(filename).name)
    return f'''attachment; filename="download"; filename*=UTF-8''{quote(name, safe='')}'''


# Deliberately exclude active formats (HTML, SVG, PDF, playlists). Unknown
# extensions still download as opaque attachments through the existing route.
PREVIEW_TYPES = {
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.gif': 'image/gif',
    '.webp': 'image/webp', '.avif': 'image/avif', '.mp4': 'video/mp4', '.m4v': 'video/mp4',
    '.webm': 'video/webm', '.mov': 'video/quicktime', '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4',
    '.wav': 'audio/wav', '.flac': 'audio/flac', '.ogg': 'audio/ogg', '.opus': 'audio/ogg',
    **{ext: 'text/plain; charset=utf-8' for ext in ('.txt', '.srt', '.vtt', '.ass', '.md', '.json', '.csv')},
}


def preview_type(filename):
    return PREVIEW_TYPES.get(Path(filename).suffix.lower())


def byte_range(header, size):
    """Return a single inclusive HTTP range, including suffix and open-ended requests."""
    match = re.fullmatch(r'bytes=([0-9]{0,19})-([0-9]{0,19})', header, re.I)
    if not match or not any(match.groups()):
        raise ValueError('bad range')
    if match[1]:
        start = int(match[1])
        end = min(size - 1, int(match[2])) if match[2] else size - 1
    else:
        start, end = max(0, size - int(match[2])), size - 1
    if start > end:
        raise ValueError('unsatisfiable range')
    return start, end
