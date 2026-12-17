"""Pure text transforms for the onboard_component pipeline.

Every function takes a file's content and returns (new_content, changed). Each
new block is cloned from an existing reference component's block in the same
file, so file-specific fields (contacts, nudges, notifications, layout) carry
over without being hard-coded here. All edits are no-ops when the new
component is already present, which makes re-runs safe.
"""

import re

ZERO_DIGEST = "sha256:" + "0" * 64
DEV_PREVIEW = "dev-preview"


# ---------------------------------------------------------------------------
# Inputs


def parse_containerfile(text: str) -> dict:
    """Downstream repo name, RHEL major, description and runtime RPMs."""
    spec: dict = {"downstream": "", "rhel": "", "description": "", "rpms": []}
    m = re.search(r'\bname="\$\{REGISTRY\}/([^"]+)"', text)
    if m:
        spec["downstream"] = m.group(1)
    m = re.search(r'^\s*description="([^"]*)"', text, re.M)
    if m:
        spec["description"] = m.group(1)
    m = re.search(r"-rhel(\d+)$", spec["downstream"]) or re.search(
        r'cpe="[^"]*::el(\d+)"', text
    )
    if m:
        spec["rhel"] = f"rhel{m.group(1)}"
    # Every install in the runtime stage (after the last FROM), with
    # backslash continuations joined so multi-line package lists are whole.
    runtime = re.split(r"(?im)^FROM\s", text)[-1].replace("\\\n", " ")
    for args in re.findall(
        r"\b(?:micro)?dnf\s+(?:-y\s+)?install\s+([^&\n;]+)", runtime
    ):
        for p in args.split():
            if not p.startswith("-") and p not in spec["rpms"]:
                spec["rpms"].append(p)
    return spec


def default_arg(component: str) -> str:
    return component.upper().replace("-", "_") + "_IMAGE"


def stream_branch(stream: str) -> str:
    """dev-preview -> main, 5-0 -> release-5.0."""
    if stream == DEV_PREVIEW:
        return "main"
    return "release-" + stream.replace("-", ".")


def stream_xy(stream: str, versions: dict) -> str:
    """X.Y version a stream ships, from config `versions` (branch -> x.y.z)."""
    full = versions.get(stream_branch(stream), "")
    return ".".join(full.split(".")[:2])


def rhel_of(downstream: str) -> str:
    """mtv-x-rhel9 -> rhel9; '' when the name has no -rhelN suffix."""
    m = re.search(r"-(rhel\d+)$", downstream)
    return m.group(1) if m else ""


def display_name(downstream: str) -> str:
    """mtv-nutanix-nfs-populator-rhel9 -> mtv-nutanix-nfs-populator."""
    return re.sub(r"-rhel\d+$", "", downstream)


# ---------------------------------------------------------------------------
# Generic helpers


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _block_end(lines: list[str], start: int) -> int:
    """End (exclusive) of the indented block that begins at *start*."""
    base = _indent(lines[start])
    j = start + 1
    while j < len(lines) and (
        not lines[j].strip() or _indent(lines[j]) > base
    ):
        j += 1
    # Don't swallow trailing blank lines.
    while j > start + 1 and not lines[j - 1].strip():
        j -= 1
    return j


def _ensure_nl(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


# ---------------------------------------------------------------------------
# pyxis-repo-configs


def _pyxis_entries(lines: list[str]) -> list[tuple[int, int]]:
    starts = [i for i, l in enumerate(lines) if re.match(r"^  - \S", l)]
    return [
        (s, starts[n + 1] if n + 1 < len(starts) else len(lines))
        for n, s in enumerate(starts)
    ]


def add_pyxis_entries(
    content: str,
    downstream: str,
    rhel: str,
    description: str,
    tags: list[str],
    namespaces: dict[str, str],
) -> tuple[str, bool]:
    """Append one repo entry per namespace, cloned from the newest such entry.

    *namespaces* maps registry namespace -> display-name suffix, e.g.
    {"migration-toolkit-virtualization": "", "mtv-candidate": "-candidate"}.
    """
    content = _ensure_nl(content)
    lines = content.splitlines(keepends=True)
    entries = _pyxis_entries(lines)
    added: list[str] = []
    for ns, suffix in namespaces.items():
        if re.search(
            rf"^\s*repository: {re.escape(ns)}/{re.escape(downstream)}\s*$",
            content,
            re.M,
        ):
            continue
        ref = None
        for s, e in reversed(entries):
            block = "".join(lines[s:e])
            if re.search(
                rf"^\s*repository: {re.escape(ns)}/\S+", block, re.M
            ) and ("Deprecated" not in block):
                ref = lines[s:e]
                break
        if ref is None:
            continue
        added.append(
            _clone_pyxis_entry(
                ref,
                ns,
                downstream,
                rhel,
                display_name(downstream) + suffix,
                description,
                tags,
            )
        )
    if not added:
        return content, False
    return content + "".join(added), True


def _clone_pyxis_entry(
    ref: list[str], ns, downstream, rhel, display, description, tags
) -> str:
    out: list[str] = []
    in_tags = False
    name_done = False
    for line in ref:
        s = line.strip()
        if in_tags:
            if s.startswith("- "):
                continue
            in_tags = False
        if (
            s.startswith("#")
            or s.startswith("eol_date:")
            or s.startswith("replaced_by_repository_name:")
        ):
            continue
        if s.startswith("base_rhel_version:") or s.startswith(
            "- base_rhel_version:"
        ):
            line = re.sub(r"(base_rhel_version:\s*).*", rf"\g<1>{rhel}", line)
        elif re.match(r"repository:\s*\S", s):
            line = re.sub(
                r"(repository:\s*).*", rf"\g<1>{ns}/{downstream}", line
            )
        elif s.startswith("content_stream_tags:"):
            out.append(line)
            item_indent = " " * _indent(line)
            out += [f'{item_indent}- "{t}"\n' for t in tags]
            in_tags = True
            continue
        elif s.startswith("name:") and not name_done:
            line = re.sub(r"(name:\s*).*", rf"\g<1>{display}", line)
            name_done = True
        elif s.startswith("long_description:"):
            desc = description.replace("'", "''")
            line = re.sub(r"(long_description:\s*).*", rf"\g<1>'{desc}'", line)
        out.append(line)
    return _ensure_nl("".join(out).rstrip("\n"))


def add_listing_repo(content: str, repo_id: str) -> tuple[str, bool]:
    """Append a Pyxis repository _id to the product listing's repositories."""
    if re.search(rf"^\s*- {re.escape(repo_id)}\s*$", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    try:
        start = next(
            i for i, l in enumerate(lines) if l.rstrip() == "repositories:"
        )
    except StopIteration:
        return content, False
    last = start
    for i in range(start + 1, len(lines)):
        if re.match(r"^\s+- \S", lines[i]):
            last = i
        elif lines[i].strip():
            break
    indent = (
        re.match(r"^(\s*)", lines[last]).group(1) if last != start else "  "
    )
    lines.insert(last + 1, f"{indent}- {repo_id}\n")
    return "".join(lines), True


def defined_repos(content: str, namespace: str) -> list[str]:
    """Delivery repos under *namespace* in the pyxis repos file, sorted."""
    return sorted(
        set(
            re.findall(
                rf"^\s+repository: ({re.escape(namespace)}/\S+)\s*$",
                content,
                re.M,
            )
        )
    )


# ---------------------------------------------------------------------------
# konflux-release-data


def add_tenant_component(
    content: str,
    ref: str,
    component: str,
    stream: str,
    containerfile: str = "",
) -> tuple[str, bool]:
    """Clone the reference Component + ImageRepository docs for a stream.

    The PaC request annotation is dropped: the forklift components carry
    `configure-pac-no-mr`, which would stop Konflux from opening the .tekton
    onboarding PR for the new component. *containerfile* overrides the
    default build/<component>/Containerfile-downstream dockerfileUrl.
    """
    name = f"{component}-{stream}"
    if re.search(rf"^\s*name: {re.escape(name)}\s*$", content, re.M):
        return content, False
    docs = re.split(r"(?m)^---[ \t]*\n", content)
    ref_name = f"{ref}-{stream}"
    comp_idx = repo_idx = None
    for i, d in enumerate(docs):
        if re.search(r"^kind: Component\s*$", d, re.M) and re.search(
            rf"^  name: {re.escape(ref_name)}\s*$", d, re.M
        ):
            comp_idx = i
        if re.search(r"^kind: ImageRepository\s*$", d, re.M) and re.search(
            rf"^  name: imagerepository-for-{re.escape(ref_name)}\s*$", d, re.M
        ):
            repo_idx = i
    if comp_idx is None or repo_idx is None:
        return content, False
    comp = docs[comp_idx].replace(ref, component)
    if containerfile:
        comp = comp.replace(
            f"build/{component}/Containerfile-downstream", containerfile
        )
    comp = re.sub(
        r"(?m)^\s*build\.appstudio\.openshift\.io/request:.*\n", "", comp
    )
    repo = docs[repo_idx].replace(ref, component)
    at = max(comp_idx, repo_idx) + 1
    docs[at:at] = [_ensure_nl(comp), _ensure_nl(repo)]
    return "---\n".join(docs), True


def uses_incrementer(content: str) -> bool:
    """Whether an RPA's tags use {{ incrementer }}: apply-mapping resolves it
    with `skopeo list-tags`, which fails on a never-pushed repo."""
    return bool(re.search(r"\{\{\s*incrementer\s*\}\}", content))


def add_rpa_mapping(
    content: str,
    ref: str,
    ref_downstream: str,
    component: str,
    downstream: str,
    stream: str,
) -> tuple[str, bool]:
    """Clone the reference mapping.components entry, inserted alphabetically.

    When the file has no reference entry (e.g. a rhel10 RPA, which never
    carries the rhel9 reference), the file's first component entry is the
    model instead.
    """
    name = f"{component}-{stream}"
    if re.search(rf"^\s*- name: {re.escape(name)}\s*$", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    ref_name = f"{ref}-{stream}"
    ref_line = next(
        (i for i, l in enumerate(lines) if l.strip() == f"- name: {ref_name}"),
        None,
    )
    if ref_line is None:
        ref_line = next(
            (
                i
                for i, l in enumerate(lines)
                if re.match(rf"\s*- name: \S+-{re.escape(stream)}\s*$", l)
            ),
            None,
        )
        if ref_line is None:
            return content, False
        ref_name = lines[ref_line].strip().removeprefix("- name: ")
        url = re.search(
            r'/([^/"\s]+)"?\s*$',
            "".join(lines[ref_line : _block_end(lines, ref_line)]),
            re.M,
        )
        if not url:
            return content, False
        ref_downstream = url.group(1)
    indent = _indent(lines[ref_line])
    entry = [
        l.replace(ref_name, name).replace(ref_downstream, downstream)
        for l in lines[ref_line : _block_end(lines, ref_line)]
    ]
    siblings = [
        i
        for i, l in enumerate(lines)
        if _indent(l) == indent and l.strip().startswith("- name: ")
    ]
    at = None
    for i in siblings:
        if lines[i].strip().removeprefix("- name: ").strip() > name:
            at = i
            break
    if at is None:
        at = _block_end(lines, siblings[-1])
    lines[at:at] = entry
    return "".join(lines), True


# ---------------------------------------------------------------------------
# forklift


def add_bundle_arg(
    content: str, ref_arg: str, arg: str, ref_downstream: str, downstream: str
) -> tuple[str, bool]:
    """Insert `ARG <arg>=...@sha256:0...` alphabetically among the *_IMAGE ARGs.

    The all-zero digest is a placeholder; the Konflux nudge from the new
    component's first build replaces it (precedent: hyperv, forklift 7dc61652d).
    """
    if re.search(rf"^ARG {re.escape(arg)}=", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    ref = next((l for l in lines if l.startswith(f"ARG {ref_arg}=")), None)
    if ref is None:
        return content, False
    new = ref.replace(f"ARG {ref_arg}=", f"ARG {arg}=").replace(
        ref_downstream, downstream
    )
    new = re.sub(r"sha256:[0-9a-f]{64}", ZERO_DIGEST, new)
    new = _ensure_nl(new)
    arg_lines = [
        i
        for i, l in enumerate(lines)
        if re.match(r"^ARG [A-Z0-9_]+_IMAGE=", l)
    ]
    for i in arg_lines:
        if lines[i][4:].split("=", 1)[0] > arg:
            lines[i:i] = [new, "\n"]
            return "".join(lines), True
    last = arg_lines[-1]
    lines[last + 1 : last + 1] = ["\n", new]
    return "".join(lines), True


def add_images_conf(
    content: str, ref_arg: str, arg: str, ref_cmp: str, cmp: str
) -> tuple[str, bool]:
    """Clone the reference `read -a split_image` / `export` pair after it.

    The file isn't sorted, so the new pair sits next to its reference.
    """
    if re.search(rf"<<< \${re.escape(arg)}\s*$", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    ref = next(
        (
            i
            for i, l in enumerate(lines)
            if l.rstrip() == f"read -a split_image <<< ${ref_arg}"
        ),
        None,
    )
    if ref is None or ref + 1 >= len(lines):
        return content, False
    pair = [
        _ensure_nl(l.replace(ref_arg, arg).replace(f"/{ref_cmp}-", f"/{cmp}-"))
        for l in lines[ref : ref + 2]
    ]
    lines[ref + 2 : ref + 2] = ["\n"] + pair
    return "".join(lines), True


def render_rpms_in(
    ref_content: str,
    ref_cmp: str,
    cmp: str,
    rpms: list[str],
    containerfile: str = "",
) -> str:
    """rpms.in.yaml for *cmp*, modeled on the reference component's file.

    *containerfile* overrides the default build/<cmp>/Containerfile-downstream.
    """
    out: list[str] = []
    in_packages = False
    for line in ref_content.splitlines(keepends=True):
        s = line.strip()
        if in_packages:
            if s.startswith("- "):
                continue
            in_packages = False
        if s == "packages:":
            out.append(line)
            out += [f"  - {p}\n" for p in rpms]
            in_packages = True
            continue
        line = line.replace(f"build/{ref_cmp}/", f"build/{cmp}/")
        if containerfile:
            line = line.replace(
                f"build/{cmp}/Containerfile-downstream", containerfile
            )
        out.append(line)
    return _ensure_nl("".join(out))


# ---------------------------------------------------------------------------
# mtv-releng


def add_cmp_mapping(
    content: str,
    ref_downstream: str,
    downstream: str,
    cmp: str,
    origin: str,
    arg: str,
) -> tuple[str, bool]:
    """Add a cmp_mappings entry in config.yaml right after the reference's."""
    if re.search(rf"^  {re.escape(downstream)}:\s*$", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    ref = next(
        (
            i
            for i, l in enumerate(lines)
            if l.rstrip() == f"  {ref_downstream}:"
        ),
        None,
    )
    if ref is None:
        return content, False
    at = _block_end(lines, ref)
    lines[at:at] = [
        f"  {downstream}:\n",
        f'    upstream: "{cmp}"\n',
        f'    origin: "{origin}"\n',
        f'    arg: "{arg}"\n',
    ]
    return "".join(lines), True


def add_line_after(
    content: str, ref_prefix: str, new_line: str
) -> tuple[str, bool]:
    """Insert *new_line* after the first line starting with *ref_prefix*."""
    if any(l.rstrip("\n") == new_line for l in content.splitlines()):
        return content, False
    lines = content.splitlines(keepends=True)
    ref = next(
        (i for i, l in enumerate(lines) if l.startswith(ref_prefix)), None
    )
    if ref is None:
        return content, False
    lines.insert(ref + 1, new_line + "\n")
    return "".join(lines), True


def add_json_pair(
    content: str, var: str, ref_key: str, key: str, value: str
) -> tuple[str, bool]:
    """Add "key": "value" to an inline single-quoted JSON shell var (var='{...}')."""
    lines = content.splitlines(keepends=True)
    for i, l in enumerate(lines):
        if l.startswith(f"{var}='{{") and f'"{ref_key}"' in l:
            if f'"{key}"' in l:
                return content, False
            body = l.rstrip("\n")
            if not body.endswith("}'"):
                return content, False
            lines[i] = body[:-2] + f', "{key}": "{value}"' + "}'\n"
            return "".join(lines), True
    return content, False


def clone_mirror_blocks(
    content: str, ref_downstream: str, downstream: str, ref_cmp: str, cmp: str
) -> tuple[str, bool]:
    """Clone every `- mirrors:` block sourcing /<ref_downstream>, names swapped.

    For files whose quay paths are parameterised (create_devel_idms.sh uses
    ${version}), so no per-stream logic is needed.
    """
    if re.search(rf"source: \S*/{re.escape(downstream)}\s*$", content, re.M):
        return content, False
    lines = content.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    changed = False
    while i < len(lines):
        line = lines[i]
        out.append(line)
        if re.match(r"^\s*- mirrors:\s*$", line):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith(
                "source:"
            ):
                j += 1
            block = lines[i : j + 1]
            out.extend(block[1:])
            if block[-1].strip().endswith(f"/{ref_downstream}"):
                out.extend(
                    l.replace(ref_downstream, downstream).replace(
                        f"/{ref_cmp}-", f"/{cmp}-"
                    )
                    for l in block
                )
                changed = True
            i = j + 1
            continue
        i += 1
    return "".join(out), changed
