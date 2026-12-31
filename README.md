# Universal Unity Assembly Dumper

**Version:** 1.1.0

Decompile and extract **any** Unity game: Mono or IL2CPP, loose files or
packed in containers.

## What it does

- Browse to a Unity game root, `GameName_Data` folder, `Managed` folder,
  or a folder containing containers. The backend is auto-detected
  (Mono vs IL2CPP, metadata version, container count) and shown in the
  status line.
- **Mono games:** decompile `Assembly-CSharp.dll` to a C# project, IL
  dump, and/or type list via ilspycmd.
- **IL2CPP games** (`GameAssembly.dll` + `global-metadata.dat`):
  - *IL2CPP dump* runs Il2CppDumper: `dump.cs`, `DummyDll\`, `script.json`.
    The C#/IL/type options then decompile the DummyDll automatically.
  - *Cpp2IL recovered IL* runs Cpp2IL `dll_il_recovery` for DLLs with
    reconstructed method bodies (best option for Unity 2023/6, where
    upstream Il2CppDumper's support ends at 2022.2).
- **Asset export** (embedded Python + UnityPy, no install needed):
  - Unpacks containers first: **CriWare `.cpk`** (native parser incl.
    CRILAYLA decompression and masked @UTF tables), `.apk`/`.xapk`/
    `.apks`/`.aab`/`.obb`/`.ipa`/`.zip`, tar-family, and `.7z`/`.rar`
    when 7-Zip is on PATH. Nested containers (xapk → apk) unpack too.
  - Loads every `.assets`/`.bundle`/`.unity3d`/`level*` file, optionally
    narrowed by the **bundle filter** regex (e.g. `unit|agumon`).
  - Exports textures/sprites (PNG), audio, text, meshes (OBJ),
    MonoBehaviour/Material/AnimationClip JSON, raw fallback for stripped
    type trees, plus `asset_index.jsonl` and `detection.json`.
  - **Skinned GLB models** (`Assets\Models\*.glb`): skeleton hierarchy,
    bone weights, inverse-bind matrices, submesh materials with embedded
    main textures, and legacy AnimationClip position/rotation/scale
    curves. Humanoid muscle clips and compressed rotation curves are
    reported as warnings, not faked — use AssetRipper for those.
- **AssetRipper export:** runs AssetRipper headless (loopback HTTP) and
  exports primary content. Best fidelity for scenes/prefabs/humanoid
  animation.
- External tools (Il2CppDumper, Cpp2IL, AssetRipper) are downloaded on
  first use from their official GitHub releases into
  `%LOCALAPPDATA%\UniversalUnityAssemblyDumper\tools`, or reused if
  already there, beside the exe under `tools\`, or on PATH. They run as
  separate processes; AssetRipper is GPL-3.0, Il2CppDumper is MIT.
- Output goes to `C:\<DumpFolderName>` (auto-filled, renamable). Old
  outputs from previous runs are cleaned so stale results can't pose as
  new ones.

<img width="885" height="630" alt="image" src="https://github.com/user-attachments/assets/c1e44436-d64b-4735-8f86-0d523c3f14a3" />

## Requirements

- ilspycmd for C#/IL/type dumps (`Install_or_Update_ilspycmd.bat`, or
  `dotnet tool install --global ilspycmd`). Asset-only and IL2CPP
  dump.cs export do not need it.
- Internet on first use of Il2CppDumper/Cpp2IL/AssetRipper (download),
  unless you pre-place them in the tools folder.
- 7-Zip on PATH only for `.7z`/`.rar` containers.

## Build the single EXE

Run `Build_SingleExe.bat` on Windows with the .NET 10 SDK and internet
access. It downloads portable Python 3.12, installs UnityPy + pygltflib,
embeds the runtime and the `extractor\` package, and publishes
`dist\UniversalUnityAssemblyDumper.exe`. Move only that EXE wherever
desired; the asset runtime unpacks to a temp folder per run.

## Command-line asset export

The embedded exporter also runs standalone:

```text
python export_assets.py <game-or-bundle> <output> [--filter REGEX]
                        [--types Texture2D,Mesh] [--no-glb]
                        [--no-containers] [--detect-only]
```

## Honest limits

- Encrypted/protected metadata or custom-encrypted bundles will fail in
  every backend tool; the log says which stage failed.
- ITOC-only CPK archives (no named TOC) are not extracted yet.
- GLB export covers legacy/generic animation curves; humanoid muscle
  clips, blend shapes, and Animator graphs need AssetRipper.
- Cpp2IL recovered IL is approximate and can be invalid in places;
  ILSpy tolerates it better than dnSpy.

## Tests

`python tests/test_extractor.py` — synthetic CPK/CRILAYLA, detection,
container traversal guard, and skinned GLB tests; no game files needed.


## History

## Fix notes for 1.0.1

- The Start Dump button now captures the checkbox states at the beginning of the run.
- The log prints which dump options are enabled.
- Old Assembly-CSharp_FULL_CS, Assembly-CSharp_FULL_IL, and Assembly-CSharp_TYPES.txt outputs are cleaned before the selected options run.

## Fix notes for 1.0.2

- Replaced the standard WinForms checkbox rendering with custom toggle controls.
- The entire green option pill is clickable, not only the tiny checkbox square.
- Selected options visibly show a green border and checkmark.
- Unchecked options stay unchecked and are skipped during dumping.

## v1.0.4 portable asset export

Run build.bat on Windows with the .NET 10 SDK and internet access. The build downloads portable Python 3.12 x64 from python.org, installs UnityPy, tests imports, and embeds the runtime and exporter into the EXE. No separately installed Python is needed. Move only dist/UniversalUnityAssemblyDumper.exe wherever desired. On asset export the runtime is unpacked into a unique temporary directory and cleaned up afterward. Assembly decompilation still uses the existing separately installed ilspycmd tool; asset-only export does not require it.

Asset output is under Assets in the dump folder: textures, sprites, audio, text, meshes and serialized JSON where supported, plus asset_index.jsonl. Stripped type trees or unsupported formats may yield raw fallback files. Use a new dump folder for each game version. The game files are not modified.

## v1.0.5 build fix

Install setuptools and wheel in the portable Python runtime, verify the build backend imports, then install UnityPy without pip build isolation to support source-only dependencies such as tpk_ar. The single-EXE packaging is unchanged.
