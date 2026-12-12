# vgm2m2vmml

Convert VGM/VGZ chiptune logs into kuma-mml2vgm MML (`.gwi`).

The converter reconstructs chip register state, native FM instruments, PSG tones, and sample playback, then writes MML that `mml2vgm` can compile back into VGM. Python 3.11 or newer is required; there are no runtime dependencies.

## Quick start

Install [uv](https://docs.astral.sh/uv/), then from the project directory:

```bash
cd D:/Projects/Other/vgm2m2vMML
uv sync
uv run vgm2m2vmml --help
```

Convert one file:

```bash
uv run vgm2m2vmml convert "D:/Music/song.vgz"
```

This writes `D:/Music/song.gwi` beside the input.

Choose the output path:

```bash
uv run vgm2m2vmml convert "D:/Music/song.vgz" -o "D:/Output/song.gwi"
```

Convert every VGM/VGZ directly inside a directory:

```bash
uv run vgm2m2vmml convert "D:/Music/rips" -o "D:/Output/gwi"
```

Directory input is not recursive. Output files use the source stem, for example `D:/Music/rips/01 Theme.vgz` becomes `D:/Output/gwi/01 Theme.gwi`.

`uv run python -m vgm2m2vmml ...` is equivalent when the console script is unavailable.

## Options

| Option | Meaning |
|---|---|
| `input` | `.vgm` or `.vgz` file, or a directory containing them |
| `-o`, `--output` | Output `.gwi` file, or output directory for batch conversion |
| `--timing musical` | Default. Chooses integer BPM and readable note lengths |
| `--timing exact` | Preserves source timing instead of musical quantization |
| `--bpm N` | Force an integer musical BPM; invalid with `--timing exact` |
| `--no-optimize` | Keep the unoptimized MML |
| `--no-loop` | Omit the loop command even when the VGM declares a loop |
| `--title TEXT` | Override the title from the VGM/GD3 metadata |
| `--strict` | Treat warnings as errors and write no output |
| `--quiet` | Suppress the success summary |

Without `-o`, output is written next to each input with a `.gwi` suffix. Existing output files are replaced atomically. File output may use `.gwi` or `.mml`; `.gwi` is the conventional choice.

Musical timing is recommended for editing. Exact timing is intended for faithful round-trips and automated comparison.

Use `report` to inspect a log without writing anything:

```bash
uv run vgm2m2vmml report "D:/Music/song.vgz"
```

It prints the VGM version, duration, loop point, clocks, chip write counts, ROM/RAM slices, DAC streams, unsupported writes, and parser warnings.

## Generated assets

Some chips require sample data. The converter writes it beside the MML:

```text
D:/Output/song.gwi
D:/Output/song_assets/
    manifest.json
    ym2612-dac-0.<hash>.bin
    ...
```

The `'@ P` definitions in the `.gwi` reference the `song_assets` directory by a relative path. Keep the MML and assets together, and compile from their containing directory. If you rename or move the `.gwi`, regenerate it so the asset paths match the new output stem.

`manifest.json` records the generated sample/asset metadata. Raw byte bodies are preserved where the target loader accepts them; WAV preimages are used only where an `mml2vgm` encoder requires a transformed input.

Output text is UTF-8 with BOM and CRLF line endings for `mml2vgm` compatibility.

## Warnings and strict mode

Unsupported chips, channels, registers, or lossy approximations are reported on stderr. By default, conversion still writes output so usable portions are retained. Common warnings include:

- YMF278B wave channels, because only its OPL3-compatible FM is converted.
- YM2610B ADPCM sample ROM, which is not yet extracted.
- Clock substitutions where the target constructs a fixed chip clock and pitch is compensated.
- Source flags or register state that the target dialect cannot represent.

Use `--strict` for batch pipelines where any warning must stop publication of the file.

## Supported chips

| Family | Coverage |
|---|---|
| YM3526, YM3812, YMF262 | OPL FM, including OPL3 pan and four-operator modes |
| Y8950 | FM and ADPCM |
| YMF278B | OPL3-compatible FM only; wave channels are skipped with a warning |
| YM2151 | OPM FM, partial key masks, LFO/noise state |
| YM2203 | FM and SSG, including SSG PCM streams |
| YM2608 | FM, SSG, rhythm, Delta-T ADPCM |
| YM2612 | FM, DAC streams, PCM sample playback |
| YM2610B | FM and SSG; ADPCM sample ROM is not yet extracted |
| OKIM6258 | DAC-stream ADPCM decoded, deduplicated and transcoded to SegaPCM |
| OKIM6295 | Four-voice phrases, ROM blocks and NMK112 banking transcoded to SegaPCM |
| AY-3-8910/YM2149 | Tone, noise, envelope, stereo, PCM streams |
| SN76489 | Tone, noise, Game Gear stereo, PCM streams |
| SCC/SCC+ | Wavetable playback and shared/independent wave RAM |
| SegaPCM | PCM bodies, bank packing, loops |
| NES APU/FDS | NES pulse/triangle/noise/DPCM and FDS wave/modulation |
| Game Boy DMG | Four DMG channels with exact register replay |
| HuC6280 | Six channels with exact register replay |
| YM2413/VRC7 | Native FM notes, presets, custom patches and rhythm; VRC7 sources use six YM2413 channels |
| C140, C352, RF5C164 | Original ROM/RAM upload and register replay |
| K053260, K054539 | Konami sample playback, including decoded ADPCM bodies |
| QSound | Native sample instruments and 16-bit register restoration |
| Pokey | Native notes, noise modes, volume envelopes |

Chips with no VGM part mapping in `mml2vgm` cannot be targeted from a VGM log. YMF271 currently remains unsupported because `mml2vgm` exposes no raw-register path for it.

## Compile the result

Conversion does not require `mml2vgm`, but the `.gwi` must be compiled before it can be played. Using a built `mvcx64`:

```bash
cd "D:/Output"
dotnet "D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/bin/Release/net10.0/mvcx64.dll" -t+ "song.gwi" "song.vgm"
```

Run the compiler from the directory containing `song_assets` so the relative sample paths resolve. `-t+` writes trace information; omit it if you only need the VGM.

A successful compile ends with `Errors : 0`. Warnings and errors are printed to the console.

## Development

Run the unit suite:

```bash
uv run python -m unittest discover -s tests
```

Run the optional external compiler tests:

```bash
uv run python -m unittest discover -s tests -p "oracle_*.py"
```

Compiler tests require `dotnet` plus `mvcx64.dll` at `D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/bin/Release/net10.0/mvcx64.dll`. Set `MVC` to an alternate compiler executable or launcher if needed. Render comparisons also use `D:/Projects/Forks/libvgm/build-mingw/bin/vgm2wav.exe`.

## License

MIT. See [LICENSE](LICENSE).
