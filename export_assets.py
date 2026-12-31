"""Export locally installed Unity assets without modifying game files.

Usage:
  export_assets.py <game-root-or-data-folder-or-bundle> <output-folder>
                   [--filter REGEX] [--types Texture2D,Mesh,...]
                   [--glb|--no-glb] [--containers|--no-containers]
                   [--detect-only]

Pipeline: detect backend -> unpack containers (CPK/APK/OBB/zip/...) ->
load each Unity serialized file / bundle (optionally filtered by name) ->
export textures/sprites/audio/text/meshes(JSON+OBJ) and skinned GLB
models with materials + legacy animations.
"""
import argparse
import collections
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from extractor import containers as containers_mod
from extractor import detect as detect_mod

BUNDLE_SUFFIXES = {".bundle", ".unity3d", ".assets"}
SKIP_DIRS = {"managed", "il2cpp_data", "mono", "monobleedingedge"}


def safe(name):
    return re.sub(r'[^\w. -]', '_', str(name)).strip(' .')[:100] or 'unnamed'


def find_unity_files(roots, name_filter=None):
    """Serialized files UnityPy can load: *.assets, bundles, level files,
    resources.assets, data.unity3d, and extensionless Addressables bundles
    whose header says UnityFS/UnityWeb/UnityRaw."""
    found = []
    pattern = re.compile(name_filter, re.IGNORECASE) if name_filter else None
    for root in roots:
        root = pathlib.Path(root)
        candidates = [root] if root.is_file() else [
            p for p in root.rglob("*") if p.is_file()
            and not any(part.lower() in SKIP_DIRS for part in p.parts)]
        for path in candidates:
            suffix = path.suffix.lower()
            name = path.name.lower()
            is_unity = (
                suffix in BUNDLE_SUFFIXES
                or name in ("data.unity3d", "resources.assets", "globalgamemanagers")
                or re.fullmatch(r"level\d+", name)
                or re.fullmatch(r"sharedassets\d+\.assets", name)
                or (suffix in ("", ".bin", ".dat") and _has_unity_header(path))
            )
            if not is_unity:
                continue
            if pattern and not pattern.search(str(path)):
                continue
            found.append(path)
    return sorted(set(found))


def _has_unity_header(path):
    try:
        with path.open("rb") as fh:
            head = fh.read(16)
        return head.startswith((b"UnityFS", b"UnityWeb", b"UnityRaw", b"UnityArchive"))
    except OSError:
        return False


def export_env(env, out, source_label, wanted_types, want_glb, index, counts):
    """Export every object in one loaded UnityPy environment."""
    failures = 0
    animation_clips = []
    renderers = []
    objects = list(env.objects)
    # container paths (bundle asset names) help grouping/filtering
    container_names = {}
    try:
        for asset_path, obj in env.container.items():
            container_names[id(obj)] = asset_path
    except Exception:
        pass

    for obj in objects:
        kind = obj.type.name
        if kind == "AnimationClip":
            try:
                animation_clips.append(obj.read())
            except Exception:
                pass
        if kind in ("SkinnedMeshRenderer", "MeshRenderer"):
            renderers.append(obj)
        if wanted_types and kind not in wanted_types:
            continue
        source = str(getattr(obj.assets_file, 'name', 'unknown'))
        name = 'unnamed'
        paths = []
        try:
            if kind in ('Texture2D', 'Sprite', 'AudioClip', 'TextAsset', 'Mesh',
                        'MonoBehaviour', 'AnimationClip', 'AnimatorController',
                        'Material', 'GameObject', 'MonoScript'):
                data = obj.read()
                name = getattr(data, 'm_Name', '') or getattr(data, 'name', '') or kind
                folder = out / {'Texture2D': 'Textures', 'Sprite': 'Sprites',
                                'AudioClip': 'Audio', 'TextAsset': 'TextAssets',
                                'Mesh': 'Meshes',
                                'MonoBehaviour': 'ScriptableObjects'}.get(kind, kind)
                folder.mkdir(parents=True, exist_ok=True)
                stem = safe(source_label) + '_' + str(obj.path_id) + '_' + safe(name)

                def write(ext, content):
                    p = folder / (stem + ext)
                    if isinstance(content, str):
                        p.write_text(content, encoding='utf-8')
                    else:
                        p.write_bytes(content)
                    paths.append(str(p.relative_to(out)))

                if kind in ('Texture2D', 'Sprite'):
                    p = folder / (stem + '.png')
                    data.image.save(p)
                    paths.append(str(p.relative_to(out)))
                elif kind == 'AudioClip':
                    for n, sample in data.samples.items():
                        write('_' + safe(n), sample)
                elif kind == 'TextAsset':
                    raw = data.m_Script
                    write('.txt' if isinstance(raw, str) else '.bin', raw)
                elif kind == 'Mesh':
                    write('.obj', data.export())
                else:
                    write('.json', json.dumps(obj.read_typetree(),
                                              ensure_ascii=False, indent=2,
                                              default=str))
                counts[kind] += 1
        except Exception as exc:
            failures += 1
            try:
                folder = out / 'Raw' / safe(kind)
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / (safe(source_label) + '_' + str(obj.path_id) + '.bin')
                p.write_bytes(obj.get_raw_data())
                paths.append(str(p.relative_to(out)))
            except Exception:
                pass
            print(f'WARN {kind} {source}:{obj.path_id}: {exc}', flush=True)
        index.write(json.dumps({
            'type': kind, 'name': str(name), 'source': source,
            'file': source_label, 'pathId': obj.path_id,
            'containerPath': container_names.get(id(obj)),
            'files': paths}, ensure_ascii=False) + '\n')

    if want_glb and renderers:
        from extractor.glb_export import export_renderer_glb
        models = out / 'Models'
        models.mkdir(parents=True, exist_ok=True)
        for obj in renderers:
            try:
                renderer = obj.read()
                glb, warnings = export_renderer_glb(renderer, animation_clips)
                go_name = 'model'
                try:
                    go = renderer.m_GameObject.read()
                    go_name = go.m_Name or go_name
                except Exception:
                    pass
                stem = safe(source_label) + '_' + str(obj.path_id) + '_' + safe(go_name)
                (models / (stem + '.glb')).write_bytes(glb)
                counts['GLB'] += 1
                for warning in warnings:
                    print(f'WARN GLB {go_name}: {warning}', flush=True)
                index.write(json.dumps({
                    'type': 'GLB', 'name': go_name, 'file': source_label,
                    'pathId': obj.path_id,
                    'files': [f'Models/{stem}.glb']}, ensure_ascii=False) + '\n')
            except Exception as exc:
                failures += 1
                print(f'WARN GLB {source_label}:{obj.path_id}: {exc}', flush=True)
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    parser.add_argument('out')
    parser.add_argument('--filter', default=None,
                        help='regex matched against bundle/asset file paths')
    parser.add_argument('--types', default=None,
                        help='comma-separated Unity types to export')
    parser.add_argument('--glb', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--containers', action=argparse.BooleanOptionalAction,
                        default=True)
    parser.add_argument('--detect-only', action='store_true')
    args = parser.parse_args(argv)

    root = pathlib.Path(args.root).resolve()
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    report = detect_mod.detect(root)
    (out / 'detection.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(f"Backend: {report['backend']}"
          + (f" (metadata v{report['metadata_version']})"
             if report['metadata_version'] else ''), flush=True)
    for note in report['notes']:
        print(f"NOTE {note}", flush=True)
    if args.detect_only:
        print(json.dumps(report, indent=2), flush=True)
        return 0

    search_roots = [root]
    if args.containers and report['containers']:
        print(f"Unpacking {len(report['containers'])} container(s)...", flush=True)
        unpacked = containers_mod.unpack_all(
            report['containers'], out / '_containers', log=lambda m: print(m, flush=True))
        search_roots.extend(unpacked)

    unity_files = find_unity_files(search_roots, args.filter)
    if not unity_files:
        # Fall back to the old behaviour: hand the whole folder to UnityPy.
        unity_files = [root]
        print('No bundle/assets files matched; loading root directly.', flush=True)
    else:
        print(f'Unity files to export: {len(unity_files)}', flush=True)

    import UnityPy
    wanted = ({t.strip() for t in args.types.split(',') if t.strip()}
              if args.types else None)
    counts = collections.Counter()
    failures = 0
    with (out / 'asset_index.jsonl').open('w', encoding='utf-8') as index:
        for unity_file in unity_files:
            label = safe(unity_file.name)
            print(f'Loading {unity_file}', flush=True)
            try:
                env = UnityPy.load(str(unity_file))
            except Exception as exc:
                failures += 1
                print(f'WARN could not load {unity_file}: {exc}', flush=True)
                continue
            failures += export_env(env, out, label, wanted, args.glb, index, counts)

    print(f'Exported: {dict(counts)}; conversion warnings: {failures}', flush=True)
    if not counts:
        raise RuntimeError('No assets converted; check warnings and Raw fallback files.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
