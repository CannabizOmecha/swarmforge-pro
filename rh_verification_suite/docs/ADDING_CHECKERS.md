# Adding Independent Checkers

RHVerify treats every checker as an auditable command-line adapter. A checker receives an export file, a constants file, and the project context; it must exit `0` only when it accepts the proof artifact.

## Configuration shape

```yaml
checkers:
  - name: my-independent-checker
    adapter: command
    language: Rust
    trusted_base: independently implemented Lean proof-term kernel
    command:
      - /opt/checkers/my-checker
      - --input
      - '{export_file}'
      - --constants
      - '{constants_file}'
      - --project
      - '{project_root}'
    required: true
    timeout_seconds: 86400
    env:
      RAYON_NUM_THREADS: '16'
```

Supported placeholders:

- `{export_file}` — proof export selected by Layer 4
- `{export_dir}` — directory containing export metadata
- `{constants_file}` — JSON list of final theorem constants
- `{project_root}` — absolute Lean project root
- `{work_dir}` — RHVerify run work directory
- `{checker_name}` — name of the current checker

## Contract

A checker must:

1. Be deterministic for a fixed export and checker version.
2. Write diagnostics to stdout/stderr.
3. Return exit code `0` for acceptance and nonzero for rejection.
4. Reject malformed, stale, incomplete, or non-corresponding exports.
5. Record its own version in diagnostics when possible.

The checker should verify that the export corresponds to the compiled project. The export metadata file contains:

- `source_manifest_sha256`
- `build_artifact_manifest_sha256`
- `export_sha256`
- `constants`

## Adding a first-class adapter

For deeper integration, add a module under `rhverify/checkers/` and implement `Checker.run(context)`. Register it in `rhverify/checkers/manager.py::build_checker`.

Use a first-class adapter only when the checker needs custom preflight, artifact extraction, or output parsing. Otherwise prefer configuration-only `command` adapters so external checker source remains separate and independently auditable.

## Examples

### nanoda-style kernel

```yaml
- name: nanoda
  adapter: command
  language: C++
  trusted_base: nanoda-style independent Lean kernel
  command: [/opt/nanoda/nanoda, '{export_file}']
```

### con-leche-style checker

```yaml
- name: con-leche
  adapter: command
  language: Rust
  trusted_base: con-leche independent proof checker
  command: [/opt/con-leche/con-leche, 'check', '{export_file}', '--constants', '{constants_file}']
```

### Project-specific raw proof-term exporter plus checker

Set `export.mode: command` and point both the exporter and checker at the same stable format.

```yaml
export:
  mode: command
  export_command:
    - /opt/rh/proof-term-export
    - --project
    - '{project_root}'
    - --constants-file
    - '{constants_file}'
    - --output
    - '{export_file}'
checkers:
  - name: raw-term-kernel
    adapter: command
    language: OCaml
    trusted_base: independent raw-term kernel
    command: [/opt/checkers/raw-kernel, '{export_file}']
```

## Operational recommendations

- Pin checker binaries by version and SHA-256 outside RHVerify, then record those hashes in your audit notes.
- Keep at least two checkers implemented in different languages or with different trusted bases.
- Run each checker on a separate machine for high-value certifications.
- Do not mark a checker optional if its rejection should block certification.
- Use `rhverify doctor` in CI to catch missing checker executables before long builds start.
