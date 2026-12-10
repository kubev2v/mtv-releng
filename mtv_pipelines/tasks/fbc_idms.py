"""Text edits for ImageDigestMirrorSet files (mtv-fbc .tekton/images-mirror-set.yaml).

The file is a flat list of blocks:

    - mirrors:
        - registry.stage.redhat.io/<ns>/<downstream>
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-<stream>/<cmp>-<stream>
        ...
      source: registry.redhat.io/<ns>/<downstream>

Edits are line-based so comments and ordering are kept as-is.
"""

import re
from typing import Callable

QUAY_PREFIX = "quay.io/redhat-user-workloads/"
DEV_PREVIEW = "dev-preview"

_MIRRORS_RE = re.compile(r"^(\s*)- mirrors:\s*$")
# quay mirror line for the dev-preview stream; the btrfs tenant uses the
# "forklift-operator-int-<stream>" application prefix.
_DEV_LINE_RE = re.compile(
    r"^(?P<indent>\s*- )quay\.io/redhat-user-workloads/(?P<tenant>[^/]+)/"
    r"forklift-operator(?P<int>-int)?-dev-preview/(?P<cmp>.+)-dev-preview\s*$"
)


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) line ranges of each `- mirrors:` block, end exclusive.

    A block ends right after its `source:` line.
    """
    blocks = []
    i = 0
    while i < len(lines):
        if _MIRRORS_RE.match(lines[i]):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith(
                "source:"
            ):
                j += 1
            blocks.append((i, min(j + 1, len(lines))))
            i = j + 1
        else:
            i += 1
    return blocks


def _source(lines: list[str], block: tuple[int, int]) -> str:
    line = lines[block[1] - 1].strip()
    return (
        line.removeprefix("source:").strip()
        if line.startswith("source:")
        else ""
    )


def stream_sort_key(stream: str) -> tuple:
    """Numbered streams ascending, dev-preview last."""
    if stream == DEV_PREVIEW:
        return (1,)
    return (0, *(int(p) for p in stream.split("-")))


def quay_mirror(tenant: str, cmp: str, stream: str) -> str:
    return f"{QUAY_PREFIX}{tenant}/forklift-operator-{stream}/{cmp}-{stream}"


def add_stream_mirrors(
    content: str,
    stream: str,
    exists: Callable[[str], bool] | None = None,
) -> tuple[str, int]:
    """Add a `<stream>` quay mirror next to every dev-preview quay mirror.

    The new line goes right before the dev-preview line (streams stay
    ascending). With *exists*, a line is only added when exists(repo_path)
    is true, where repo_path is the quay path without the "quay.io/" host.
    Returns (new_content, lines_added).
    """
    lines = content.splitlines(keepends=True)
    out: list[str] = []
    added = 0
    for i, line in enumerate(lines):
        m = _DEV_LINE_RE.match(line.rstrip("\n"))
        if m:
            new = (
                f"{QUAY_PREFIX}{m['tenant']}/forklift-operator{m['int'] or ''}-"
                f"{stream}/{m['cmp']}-{stream}"
            )
            block_lines = _block_mirror_lines(lines, i)
            if new not in block_lines and (
                exists is None or exists(new.removeprefix("quay.io/"))
            ):
                out.append(f"{m['indent']}{new}\n")
                added += 1
        out.append(line)
    return "".join(out), added


def _block_mirror_lines(lines: list[str], idx: int) -> set[str]:
    """Mirror values of the block containing line *idx*."""
    start = idx
    while start > 0 and not _MIRRORS_RE.match(lines[start]):
        start -= 1
    values = set()
    for line in lines[start + 1 :]:
        s = line.strip()
        if s.startswith("source:") or _MIRRORS_RE.match(line):
            break
        if s.startswith("- "):
            values.add(s[2:].strip())
    return values


def _add_missing_streams(
    lines: list[str],
    blocks: list[tuple[int, int]],
    tenant: str,
    cmp: str,
    streams: list[str],
) -> tuple[str, int]:
    """Add each requested stream's quay mirror missing from *blocks*.

    A new line goes before the first of the component's quay mirrors with a
    later stream, else right before `source:`, so streams stay ascending.
    """
    own = re.compile(
        rf"^{re.escape(QUAY_PREFIX + tenant)}/forklift-operator-"
        rf"(\d+-\d+|{DEV_PREVIEW})/{re.escape(cmp)}-\1$"
    )
    inserts: dict[int, list[str]] = {}
    for start, end in blocks:
        present: dict[str, int] = {}
        indent = ""
        for i in range(start + 1, end - 1):
            s = lines[i].strip()
            if not s.startswith("- "):
                continue
            indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
            m = own.match(s[2:].strip())
            if m:
                present[m.group(1)] = i
        if not indent:
            continue
        for stream in sorted(streams, key=stream_sort_key):
            if stream in present:
                continue
            later = [
                i
                for s, i in present.items()
                if stream_sort_key(s) > stream_sort_key(stream)
            ]
            at = min(later) if later else end - 1
            inserts.setdefault(at, []).append(
                f"{indent}- {quay_mirror(tenant, cmp, stream)}\n"
            )
    if not inserts:
        return "".join(lines), 0
    out: list[str] = []
    for i, line in enumerate(lines):
        out.extend(inserts.get(i, []))
        out.append(line)
    return "".join(out), sum(len(v) for v in inserts.values())


def add_component_blocks(
    content: str,
    ref_downstream: str,
    downstream: str,
    cmp: str,
    streams: list[str],
    tenant: str = "rh-mtv-1-tenant",
) -> tuple[str, int]:
    """Clone every block whose source ends with /<ref_downstream> for a new image.

    The clone keeps the reference's non-quay mirrors (e.g. the stage registry)
    with the image name swapped, and gets exactly one quay mirror per
    requested stream. It is inserted right after the reference block.
    When blocks for /<downstream> already exist, only the requested streams'
    missing quay mirrors are added to them (e.g. a later dev-preview run).
    Returns (new_content, changes) — blocks added, or mirror lines added.
    """
    lines = content.splitlines(keepends=True)
    blocks = _blocks(lines)
    existing = [
        b for b in blocks if _source(lines, b).endswith(f"/{downstream}")
    ]
    if existing:
        return _add_missing_streams(lines, existing, tenant, cmp, streams)

    ordered = sorted(streams, key=stream_sort_key)
    inserts: dict[int, list[str]] = {}
    for b in blocks:
        source = _source(lines, b)
        if not source.endswith(f"/{ref_downstream}"):
            continue
        head = lines[b[0]]
        indent = ""
        new_lines = [head]
        for line in lines[b[0] + 1 : b[1] - 1]:
            s = line.strip()
            if not s.startswith("- "):
                continue
            indent = line[: len(line) - len(line.lstrip())]
            value = s[2:].strip()
            if value.startswith(QUAY_PREFIX):
                continue
            new_lines.append(
                f"{indent}- {value.removesuffix(ref_downstream)}{downstream}\n"
            )
        if not indent:
            continue  # reference block without mirrors; nothing to model on
        new_lines += [
            f"{indent}- {quay_mirror(tenant, cmp, s)}\n" for s in ordered
        ]
        src_line = lines[b[1] - 1]
        new_lines.append(src_line.replace(ref_downstream, downstream))
        if not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"
        inserts[b[1]] = new_lines

    if not inserts:
        return content, 0
    out: list[str] = []
    for i, line in enumerate(lines):
        out.append(line)
        if i + 1 in inserts:
            if not line.endswith("\n"):
                out[-1] = line + "\n"
            out.extend(inserts[i + 1])
    return "".join(out), len(inserts)
