# Phased VGM to mml2vgm MML converter

## Context

Build a standalone Python 3.11+ converter in the empty `D:/Projects/Other/vgm2m2vMML` workspace. It reads VGM 1.00–1.71 and gzip-compressed VGZ and writes kuma-mml2vgm `.mml` text plus referenced sample assets. Use `D:/Projects/Other/vgm2sionmml` for the conversion/model/renderer patterns and `D:/Projects/Forks/vgm2151fur` for accurate register-state, data-block, timing and sample-extraction algorithms; `D:/Projects/Forks/libvgm` and `mml2vgm/Corex64` are behavioral references.

The baseline is explicitly limited to this phased chip list:

1. SN76489 as the first end-to-end vertical slice.
2. YM3526, YM3812, YMF262 and the OPL3-compatible FM half of YMF278B.
3. YM2151.
4. YM2203, YM2608 and YM2612.
5. AY-3-8910/YM2149 and SCC/SCC+ (K051649/K052539).
6. Y8950 and the baseline sample paths: YM2608/Y8950 Delta-T, YM2612 DAC, SN76489/AY/OPN-SSG PCM and SegaPCM.

YMF278B contributes only OPL3-compatible FM tracks emitted as YMF262. Print a warning naming its 24 unsupported wave/sample channels and their key-on count; do not emit OPL4 wave tracks or assets. Other chips are recognized, timed and reported as unsupported until later phases. Once the baseline is green, later phases add YM2610B, RF5C164, C140, C352, QSound, K053260/K054539, HuC6280, NES/FDS, DMG, POKEY and YMF271 through the same chip registry; do not leave inert decoders for them in the baseline.

Default output favors readable musical MML, as selected by the user: infer an integer BPM, quantize to a 1920-clock whole note and use conventional lengths/repeats when possible. `--timing exact` fixes `T120` and `ClockCount=88200`, making one MML clock one 44.1 kHz VGM sample. Both modes preserve source event order and the structural song loop; only musical mode may quantize event times.

## Approach

### Phase 0 — package, parser, timing and SN76489 vertical slice

#### 0.1 Package and CLI contract

Create a flat package, matching both Python reference projects:

- `pyproject.toml`: setuptools, package `vgm2m2vmml`, Python `>=3.11`, no runtime dependencies, console script `vgm2m2vmml = vgm2m2vmml.cli:main`.
- `vgm2m2vmml/{__init__,__main__,cli,convert,vgm,model,pitch,timing,optimize,assets,mml}.py`.
- `vgm2m2vmml/chips/{__init__,common,psg,opl,opm,opn,scc,samples}.py`; create chip modules only in their implementation phase.
- `tests/` with stdlib `unittest`, `tests/vgm_builder.py`, family `test_*.py` modules and `oracle_*.py` external roundtrip tests (the different prefix keeps them out of normal unit discovery).

CLI:

```text
vgm2m2vmml convert INPUT [-o OUTPUT] [--timing musical|exact]
                       [--bpm N] [--no-optimize] [--no-loop]
                       [--title TEXT] [--strict] [--quiet]
vgm2m2vmml report INPUT
```

- `INPUT` is one `.vgm`/`.vgz` or a directory. Reuse `vgm2sionmml/cli.py:_iter_inputs`: sorted immediate children with either extension. Default output is `<stem>.mml` beside a source file or under the requested output directory.
- `--timing musical` is default. `--bpm` accepts an integer 1–1200 and is invalid with `--timing exact`; mml2vgm has no decimal tempo command.
- Assets go in `<output-stem>_assets/`; use relative forward-slash paths in MML. Create the directory only when assets exist. Conversion returns all text/asset bytes before writing. Write via same-directory temporary files and `Path.replace`; never delete unrelated files. Content hashes in asset filenames make stale files harmless.
- `ConversionResult` contains `text`, `assets: dict[str,bytes]`, `manifest`, `warnings` and stats for tracks, notes, voices, samples, raw fallbacks, quantization and optimization. When assets exist, write `<output-stem>_assets/manifest.json` with each SHA-256, source chip/instance/block/address range, target layout, encoding, rate and loop geometry.
- Warnings cover unsupported chips/channels, missing ROM, approximations and unrepresentable writes; print them to stderr. `--strict` turns any warning into a per-file nonzero failure and suppresses that file's outputs. Malformed/truncated input and I/O failures are always errors. `--quiet` suppresses success output, not warnings/errors.
- `report` performs no writes and prints version, actual stream duration, header duration, structural loop sample, GD3 fields, chip instances/clocks/write counts, ROM coverage, DAC streams and unsupported-chip counts.

#### 0.2 Complete VGM substrate

Adapt the bounded reader/model from `vgm2sionmml/vgm.py`, then port full bank/stream behavior from `vgm2151fur/vgm.py`; validate dispatch against `libvgm/player/vgmplayer.cpp` and `vgmplayer_cmdhandler.cpp`.

- Detect gzip by `1F 8B` magic, then validate `Vgm `, version-dependent data offset, relative EOF/GD3/loop/data/extra-header offsets and every fixed/dynamic command bound. Parse GD3 UTF-16LE, recording rate, chip flags, total/loop metadata and extra-header chip clocks/volumes.
- Raw clock bit 30 declares a second instance; bit 31 is chip-specific, not a dual flag. Instance 0 uses `raw & ~0xC0000000`; instance 1 uses its first matching extra-header clock or inherits instance 0. Extra-header clock records have a `u8` count followed by 5-byte records and apply only to instance 1. Volume records are 4 bytes and select instance with flags bit 0. Never replace a valid source clock with a default.
- Port the complete 256-entry `_CMD_INFO` opcode/length table from `libvgm/player/vgmplayer_cmdhandler.cpp:20-279`, not a subset of chip ranges. This includes AY stereo `31`, known commands `40`–`44` and `C9`, dual-chip `30`/`3F`/`A0`–`AF`, waits, data/PCM commands and fixed-length reserved tails `CA`–`CF`, `D7`–`DF`, `E2`–`FF`. An opcode marked invalid is an error; an opcode marked known-unknown/reserved is skipped by its specified length with a warning. Known non-baseline writes remain timestamped `ChipWrite`s and generate unsupported warnings, preserving stream synchronization. Parse AY stereo `31` but emit an explicit unrepresentable-stereo warning rather than silently applying an incorrect AY pan.
- Keep integer 44,100 Hz timestamps and a sequence number for stable same-sample order. `80`–`8F` records one YM2612 bank byte at the current timestamp, then advances by the low nibble (no `+1`); an out-of-range cursor suppresses the write. `E0` seeks bank 0. Record `90`–`95` as stream state/`DacPlay` intervals rather than expanding long streams into millions of writes. Implement length units, reverse/step/size flags, bank item tables and interruption from `Cmd_DACCtrl_*` and `emu/dac_control.c`.
- Parse uncompressed/compressed data blocks, type-`7F` compression tables, bit-31 instance selection, ROM/RAM destination and declared size, `68` bank copies, zero-length rules and RF5C bank adjustment. Port `_decompress_data_block`/`_parse_compression_table` from vgm2151fur. Keep `RomSlice`s sparse and never allocate to an untrusted declared ROM size; materialize only checked referenced ranges. Calculate each block's next command position up front, avoiding libvgm's early-return desynchronization bug.
- Record the timestamp at a validated header loop-command offset (`dataOffset <= loopOffset < dataEnd`); this is the structural `loop_sample`. With no valid loop offset, return no structural loop, even when loop-length metadata is nonzero; warn about the ignored inconsistent metadata instead of inventing an end-of-file loop. Use actual `0x66` position for duration, warning if it differs from a nonzero header total by more than 4,410 samples. Do not move a valid loop marker to match musical content.
- Reproduce libvgm's main-volume decoding exactly: byte `0x7C <= 0xC0` gives `gain8x8 = byte << 3`, `0xC1` gives `-0x40 << 3`, and later values give `(byte-0x100) << 3`; main gain is `2**(gain8x8/256)`. For each extra-header chip/linked-SSG entry, compute the effective absolute or relative 8.8 linear chip volume, then divide by the libvgm default for that chip, linked state and instance count so the result is a relative gain, not a second application of the default. SCC's `*8/5` patch cancels in that ratio. Apply `main_gain*chip_gain` to the corresponding notes' gain before target `v`/`V`/carrier-TL mapping; never bake gain into extracted sample bytes. Clamp only at the target's register range and report maximum resulting gain error and affected chip/instance.
- Model: `ChipWrite`, `RomSlice`, `DacPlay`, `Note`, `Voice`, `WaveTable`, `SampleBody`, `SampleHit`, `RawWrite`, `Track`, `Song`. Tracks are monophonic hardware voices with absolute sample positions and pitch/gain/pan/wave/operator control-point lists. Held writes become control points; only a real retrigger starts a new note. Retain source semantics here, without Furnace E5/pattern or SiON module constraints.

#### 0.3 Timing, pitch and native text

Implement two `TimingConfig`s:

- `exact`: `ClockCount=88200`, `T120`, `ticks=source_samples`.
- `musical`: `ClockCount=1920`, `ticks=round(source_samples*bpm*1920/(240*44100))`.

Port the bounded onset-lattice and shape scorer in `vgm2sionmml/optimize.py:detect_bpm`, changing candidate generation to integer BPM 30–300 and forced integer 1–1200. Reuse its 4,000-event preselection, 1,200-note/track samples, 48-candidate cap, control-point cost and 120 BPM tie preference. Fewer than 24 usable onset deltas selects 120 BPM.

Quantize each track deterministically: clamp to song end, round start/end/control positions, collapse zero-length control intervals to the later value, preserve at least one tick for a retrigger and never reorder same-source-time events. Split held notes at the loop tick, reconstruct post-loop state, emit `L` on `Cn1` and pad every track to the same total. `--no-loop` only omits `L`. Stats include maximum/RMS onset error in VGM samples.

`pitch.py` contains separate source-frequency decoders and target forward/inverse mappings, cached by chip/register key. Compute source pitch from its actual clock, then find the nearest note/octave/raw-detune representation against mml2vgm's concrete target clock and `FNUM` algorithm. Do not assume generated VGM clocks can equal arbitrary input clocks: `SourceParser` has no working part-frequency override, and constructors emit fixed clocks. Compensate pitch/sample rate instead and report clock substitutions. Never use raw pitch-register fallback where a different target clock would change pitch.

`mml.py` emits the compiler's actual source conventions: UTF-8 BOM and CRLF; active lines begin with `'`; track selector and MML are separated by whitespace. Header:

```mml
'{
TitleName=...
GameName=...
SystemName=...
Composer=...
ReleaseDate=...
Converted=vgm2m2vmml
Notes=...
Format=VGM
Version=1.71
ClockCount=1920
ModeBeforeSend=None
Octave-Rev=FALSE
EnableGGStereoDCSG=TRUE
}
'Cn1 T120
```

Set `ClockCount=88200` in exact mode; set `IsK052539=TRUE` only for SCC+ input; set `EnableGGStereoDCSG=TRUE` only when Game Gear stereo writes occur. Sanitize CR/LF, braces and semicolons in metadata. `--title` overrides only `TitleName`.

Use explicit `o`, `l`, `q0`, `v`/`V`, `p` and instrument state per track. Notes/rests use conventional `n` lengths when exact on the selected grid and `#n` direct clocks otherwise; split lengths above the parser's 65535 limit into direct-clock pieces. Numeric `&n`/`^n` extends a held note without key-off; a note-to-note `&` is used only when there is no retrigger or intervening state write. `[...]n` is an inline repeat, while only `L` creates the VGM song loop.

Raw `y<reg>,<value>` is a last-resort semantic fallback for non-pitch state with no exact native command. Preserve same-timestamp sequence and do not deduplicate strobes. Frequency-sensitive writes must use the target-clock pitch mapper instead. Unsupported YMF278B port-2/wave writes and non-baseline chip writes never produce fake `y` commands.

#### 0.4 SN76489 proof and reusable optimizer

Adapt `vgm2sionmml/chips/psg.py`'s SN76489 latch decoder and vgm2151fur `sn76489.py` improvements:

- Decode three tone channels and one noise channel, latched/continuous period bytes, attenuation, noise mode/tapped period and Game Gear stereo.
- Map source period to the nearest target period through `pitch.py`, volume 0–15 directly to `v`, noise to `w` and tapped period to `wf`; emit `S1`–`S4` and `Ss1`–`Ss4` for two instances.
- Treat attenuation 15 as silence. A clear attenuation attack may begin a note; gradual swells become held-note volume points. Do not create a key-on for every volume write.

Build the token IR now. Tokens classify time advance, persistent state, note boundaries and direct writes. `optimize.py` performs only equivalence-preserving transforms:

- Select a frequent simple default `l<n>`/`l#<n>` when it saves text; exceptions carry explicit lengths.
- Remove redundant persistent-state commands only after target-forward evaluation proves no register difference; never remove repeated direct writes.
- Port the exact-cycle portion of vgm2151fur `_macro_series`/`_macro_series_delay` for pitch and volume control streams: detect periods 2–128, optional lead-in and first-cycle loop, and leading-delay runs. Use `'@ ARP No,Mode,...` with relative deltas, `#n` tick durations and `|`; mode bit 0 selects tied notes and bit 1 selects raw-frequency deltas. Use `'@ VAR No,0,...` for volume deltas. Allocate separate ARP and VAR ID namespaces 0–255. Emit native `AP`/`VP` selection only when mml2vgm forward simulation reproduces every quantized value and time exactly. Natural non-looping completion resets `arpDelta`/`varpDelta` to zero, so append `e` whenever a trimmed final value must persist, and include post-completion time in equivalence checks. Do not copy tolerant LFO-tail search, lossy step thinning or Furnace macro sentinel/speed rules. Near-cycles remain explicit control points.
- Compress immediately repeated, time-balanced blocks into `[...]n` only with no `L`, unmatched tie, cross-block state dependency or side-effectful boundary. mml2vgm repeats do not restore state.
- Reuse mml2vgm alias syntax for shared phrases: definitions `'%m0 <tokens>`, invocations `%m0`, with deterministic `m0,m1,...` names. Adapt the greedy savings pass from `vgm2sionmml/optimize.py:find_macros`, replacing SiON `#A` syntax with these aliases. An alias body must be time-balanced, state-safe and cheaper than expansion; invocation continues in the caller's current state.
- Instrument/wave/sample deduplication is always enabled. `--no-optimize` disables only control-curve macros, default lengths, repeats and aliases.

Verification gate: synthetic SN76489 tone/noise/second-instance/Game Gear logs convert, compile with mml2vgm and reparse with equivalent pitch, volume, stereo, key timing and loop. Optimized and unoptimized forms produce identical canonical register events.

### Phase 1 — OPL/OPL2/OPL3, Y8950 FM and YMF278B FM-only

Adapt `vgm2sionmml/chips/opl.py`, then port relevant state handling from `vgm2151fur/opl.py`. Keep its tested operator maps, including OPL multipliers `11→10`, `13→12`, `14→15`, and four-op output carrier rules; do not copy its SiON rhythm approximations or automatic note cap because mml2vgm receives the original patch/envelope.

- Support YM3526 `I01`–`I14`, YM3812 `J01`–`J14`, YMF262 `D01`–`D23`, and Y8950 `B01`–`B14`, including secondary aliases `Is/Js/Ds/Bs`.
- Emit two-op `'@ L` definitions with `AR DR SL RR KSL TL MT AM VIB EGT KSR WS`, then `CNT FB`. Emit OPL3 four-op `'@ L4` with four operator rows and `CNT1 CNT2 FB`. Deduplicate by full audible patch including connection/4-op/rhythm flags, excluding frequency and transient key state.
- Cover normal two-op channels, OPL3's six 4-op pairs, rhythm BD/SD/TC/HH/CY and operator TL automation. On rhythm transitions, close incompatible FM notes and emit `m1`/`m0` in source order; channels 7–9 cannot remain independent melodic voices while rhythm owns them.
- Y8950 uses the OPL1 FM map and rhythm parts now; `B15` is added in Phase 5. Its Delta-T writes must not be mistaken for FM registers.
- YMF278B reuses only the OPL3-shaped port-0/1 FM decoder. Compute source frequency with the OPL4 base (`32768*684` in vgm2151fur `opl.py`) before converting to YMF262 notes. Emit `D` tracks and `'@ L`/`'@ L4` patches, never OPL4 register writes. Ignore port 2 and all 24 wave channels, emitting `YMF278B wave channels unsupported: N key-ons skipped; only OPL3 FM converted to YMF262`.
- Use `y` for non-pitch OPL global state only when no equivalent native command exists; YMF278B is excluded from raw fallback because the target chip/clock differs.

Verification gate: A4 fixtures for every OPL variant, OPL3 four-op/rhythm, TL sweeps, Y8950 FM/rhythm and YMF278B FM compile with correct operator order and pitch. An OPL4 fixture with RAM descriptors and wave key-ons yields no wave assets/tracks and prints the explicit unsupported-sample warning.

### Phase 2 — YM2151

Adapt `vgm2sionmml/chips/opm.py` and vgm2151fur's OPM key-on burst/pitch handling:

- Decode all eight channels, KC/KF, `$08` operator key masks, algorithm/feedback, all operator registers, pan/PMS/AMS, noise and hardware LFO.
- Preserve mml2vgm operator order S1,S3,S2,S4 in `'@ M` rows `AR DR SR RR SL TL KS ML DT1 DT2 AME`, followed by `AL FB`. Unkeyed operators use maximum TL in the patch identity; partial key masks remain separate note states rather than being promoted to full chords.
- Merge same-burst setup writes using the vgm2151fur settle behavior, but preserve a genuine later mid-note trajectory. Close/open notes on actual mask transitions, suppressing key-off around immediate retriggers.
- Emit `X1`–`X8`/`Xs1`–`Xs8`, `p0`–`p3`, `v0`–`v127`, native noise `P0/1`+`w`, and `M...H` hardware LFO when exact. Other non-pitch LFO/noise state can use direct `y` with source sequence preserved.

Verification gate: OPM A4/non-default-clock, partial key masks, patch dedup, pan/PMS/AMS, noise and held-pitch cases pass canonical register comparison after mml2vgm compilation.

### Phase 3 — YM2203, YM2608 and YM2612 tonal engines

Adapt `vgm2sionmml/chips/opn.py` plus the OPN SSG portion of `psg.py`, then port vgm2151fur `{ym2203,ym2608,ym2612}.py` latch and key behavior.

- Decode OPN high/low frequency latches exactly: high is held until low commits. Handle normal channels, channel-3 per-operator frequencies, explicit `$28` masks and immediate retriggers. Do not synthesize CSM timer key-ons; preserve representable timer state and warn once.
- Emit extended OPN `'@ N` rows `AR DR SR RR SL TL KS ML DT AM SSGEG`, then `AL FB`, preserving AM/SSG-EG and S1,S3,S2,S4 order. Use separate patch identities for pan/PMS/AMS and unkeyed masks; normalize only through mml2vgm's own carrier-volume behavior.
- Parts: YM2203 `N1`–`N3`, CH3 EX `N3`–`N6`, SSG `N7`–`N9`; YM2608 `P01`–`P09`, SSG `P10`–`P12`, rhythm `P13`–`P18`; YM2612 `F1`–`F6`, CH3 EX `F3`/`F7`–`F9`, DAC on `F6` in Phase 5. Use `Ns/Ps/Fs` for second instances.
- Cover YM2608 rhythm key/level/pan/total volume and OPN SSG tone/noise mixer, hardware envelope and pitch-synchronized envelope. Rhythm has no external sample assets in this phase. YM2612 FM6 notes are suppressed only while DAC enable is active.
- Channel-3 special modes use native `EXON`/`EXOF` and per-slot commands when they round-trip exactly; otherwise split semantic note states and use direct non-pitch `y`. Do not reduce three-slot chords to one voice.
- Keep YM2610B decoding out of this baseline even though the sibling OPN module recognizes it; report it as a later-phase chip.

Verification gate: OPN A4 and non-default clocks, high/low latch transients, partial masks, CH3 EX, OPNA SSG/rhythm, YM2612 DAC/FM6 exclusion and dual instances compile with correct part maps, pitch and note boundaries.

### Phase 4 — standalone AY and SCC/SCC+

Reuse the Phase 0/3 SSG primitives for standalone AY-3-8910/YM2149 and add SCC:

- AY: three tone channels with shared noise, mixer, volume and hardware envelope; emit `A1`–`A3`/`As1`–`As3`, `P`, `w`, `EH*` and `HS*`. Respect source clock/type/flags before target-clock pitch mapping. CPU-fed PCM waits for Phase 5.
- SCC: adapt `vgm2sionmml/chips/scc.py` and vgm2151fur `scc.py`; decode periods, volume and channel key gates, and preserve each waveform as exactly 32 raw bytes (do not unpack its signed-nibble pairs; mml2vgm writes these bytes directly). Deduplicate exact images and emit `'@ H` rows in mml2vgm's 32-value format, `K1`–`K5`/`Ks1`–`Ks5`.
- The header variant bit selects SCC+ (`IsK052539=TRUE`). Ordinary SCC (`FALSE`) shares the channel-4 waveform with channel 5; SCC+ gives all five channels independent wave RAM. Close/reconfigure affected notes when an ordinary-SCC write to shared wave RAM would change the sounding neighbor; never treat either variant as a six-channel chip.

Verification gate: AY tone/noise/envelope and SCC wave dedup, pitch, ordinary-SCC shared-channel and SCC+ independent-channel cases compile and preserve wave bytes and audible channel state.

### Phase 5 — Y8950 and baseline sample extraction

Implement `assets.py` and `chips/samples.py` around source regions and target preimages, not fixed-time audio slices.

#### 5.1 Shared asset/layout rules

- `SampleBody` retains source chip/instance/range, original bytes/encoding, actual played-rate trajectory, loop geometry and hits. Hash names for identity but compare full bytes/metadata for dedup. Instances remain distinct even with equal bodies.
- Port sparse-ROM coverage checks and natural playback integration from vgm2151fur. Extract only triggered regions. Missing bytes produce named warnings and rests, never zero-filled phantom samples.
- Use raw `.bin` when the mml2vgm loader accepts the desired source encoding; use mono 8/16-bit PCM WAV only if a target requires conversion. No global gain, preferred-rate resampling or Furnace-specific lossy nearest-anchor clustering.
- For compiler transforms without a raw-upload path, generate an input **preimage** that the concrete mml2vgm encoder maps to the intended chip bytes. SN/AY level transforms use 8-bit inputs; Y8950 tries 8-bit raw then signed 16-bit WAV as detailed below. Test candidates against a Python port of the target transform and cache state transitions. If no exact preimage exists in the allowed domains, skip that body with a named warning and rests; never substitute a nearest/lossy encoding while claiming equivalence.
- Definition IDs are allocated in first-use order, separately for OPN, OPM, OPL, waveform, PCM, ARP and VAR namespaces, maximum 256 each. Never replace an existing ID with different content. PCM overflow uses direct address/register playback only for YM2608 and SegaPCM, where `PD` can upload the regions independently of `PI`; every other baseline PCM-namespace overflow is a specific per-file budget error, never a silent drop or lossy cluster.
- `PD`/`PI` is used only where the concrete class supports both. Split every SegaPCM `PD` declaration into adjacent chunks of at most 64 KiB, including direct-register fallback uploads, to keep bank windows explicit and the layout valid for either asset type. Raw `.bin` bypasses `segaPcm.Encode`; any non-raw/WAV declaration must also stay at or below 64 KiB because that encoder truncates larger input. Cap each SegaPCM chip instance's target image at 2 MiB; target bank 32 would wrap `(pcmBank&0x3f)<<2` to bank 0, so exceeding that cap is a hard per-file budget error rather than aliasing later bodies.

#### 5.2 YM2608 and Y8950 Delta-T

Port `vgm2151fur/ym2608.py` Delta-T and `y8950.py` collectors plus shared `ym2610.py` hit/body types:

- Track control execute/repeat/reset, start/end, delta-N, level and L/R state, natural one-shot ends and mid-note trajectories. Address units are memory-dependent: shift 5 (32 bytes) for ROM/8-bit DRAM and shift 2 (4 bytes) for 1-bit DRAM, exactly as `ymdeltat.c` and vgm2151fur `replay_deltat_memory`; do not hard-code 32 bytes. OPNA external-memory write mode replays `$108` writes to reconstruct RAM before slicing, and the collector retains each hit's raw start/end register values alongside absolute byte ranges.
- YM2608 supports `PD` and `PI` (`_canUsePI=true`, block type `0x81`). Upload original ADPCM bytes at their original absolute destinations with `PD`. `P19` instrument selection emits start as `startAdr>>2` and end as `(endAdr-4)>>2`, so a `PI` declaration is an address **preimage**, not the raw byte range: for desired raw start register `S` and end register `E`, emit `StartAdr=S*4` and `EndAdr=E*4+4`. This produces the source registers after mml2vgm's conversion; hardware then applies the selected memory shift. Use these `PI` instruments with semantic `P19` notes only for one-shots.
- `YM2608.OutAdpcmKeyOn` always writes `0xA0`, so native `P19` notes cannot loop. For every repeat hit, keep the `PD` upload but bypass `PI` note playback: emit direct port-B `y` writes on `P19` for control2/memory type, the raw start/end registers, target-clock-adjusted prescale/rate, level/pan, then `y$00,$B0` at key-on and `y$00,$01` at key-off/reset. Preserve subsequent mid-note writes in source order. This direct-loop path does not consume a `PI` ID.
- Y8950 has no `StorePcmRawData` override or `PI` support, so `PD` is invalid. Port `EncAdpcmA.YM_ADPCM_B_Encode(..., isY8950=true)` starting at `xn=0`, `stepSize=127`. First try an 8-bit raw preimage by testing all 256 candidate bytes per source nibble. If unreachable, try a signed 16-bit PCM WAV preimage: restrict the search to the target nibble's sign side of `xn` and binary-search the full signed 16-bit domain against the encoder's monotonic magnitude calculation, then advance exact predictor/step state. Pack high nibble first. Use 8-bit raw or 16-bit WAV accordingly for `'@ P` on `B15`, option `0` for ROM one-shot and option `2` for ROM repeat. Skip only a body unreachable in both domains, with a named warning and rests.
- Simulate Y8950 `StorePcm`'s free-bank allocation in declaration order to know each encoded body's `target_start`. Always emit direct `y` after every `@n` because source addresses are relocated and the compiler caches its own addresses: write start registers from `target_start>>5` low/high, set `target_end=target_start+original_body_length-1`, then write raw end value `(target_end-31)>>5` low/high. This is the inverse of libvgm's `end=(register<<5)|31` decoding and excludes encoder padding. Do not restore the original numeric source address and do not rely on `SetADPCMAddress`'s relocated `endAdr` conversion.
- Choose modal actually played delta-N for each instrument's reference rate and encode other hits through target pitch controls. Missing type-`0x88`/`0x81` memory produces the documented warning and rests, never a sounding ADPCM part. Pre-verify every emitted Y8950 asset by running the Python encoder and comparing the complete intended ADPCM bytes, including its 32-byte storage padding policy.

#### 5.3 YM2612 DAC and PSG PCM

Port the source-bank path in `vgm2151fur/ym2612dac.py`, keeping source semantics separate from Furnace row/budget policy:

- Convert bank bytes once with `(x-0x80)&0xff` for analysis, but store the original unsigned bytes for mml2vgm `P`. Group by exact bank offset and trimmed-mean wait, with the 0.35-sample cluster split, longest prefix body and modal positive wait (`rate=round(44100/wait)`, clamped 1–192000).
- End runs on DAC enable transitions; split at 2,048-sample silent gaps; drop flat/near-silent bodies (peak ≤2); split bodies ≥8192 frames when longest silence exceeds 40%; join only consecutive one-use equal-rate/equal-pan bodies. Prefix reads share the longer body with source-timed key-off. `$93` streams retain declared rate, length units, reverse/step and interruption; normalize reverse and stride into asset-byte order. mml2vgm emits `$93` mode `0x01` without loop bit `0x80`, so expand each source loop into repeated sample hits at computed loop boundaries until its source stop/song end, rather than dropping the loop or claiming native loop support. Direct `$2A` fallback uses attack detection, not arbitrary fixed chunks.
- Emit raw `.bin` and `'@ P` on `F6` with `m1`. Do not import Furnace's 240-body/120-slot cap or similar-body timing shifts. YM2612 has no raw-upload/`PI` escape for excess bodies, so any body that cannot share one of the 256 PCM IDs is a hard budget error rather than an approximate mapping.
- Port `psg_dac.py` and `ssgpcm.py` for SN76489, standalone AY and OPN SSG. Preserve their detection thresholds, attack/silence splitting, rate inference and exact dedup. Generate preimages for SN76489's arithmetic 4-bit conversion and AY's `EmitTable` quantization; emit `P` instruments and `m1` on the relevant PSG part. Use the modal source rate and direct clock timing.

#### 5.4 SegaPCM

Port `vgm2151fur/segapcm.py` completely, including its four-sample register-burst model, live cursor/seek retrigger, bank/loop/end mapping, natural stops and mid-note pitch/volume points:

- ROM address is `((ctrl&bankmask)<<bankshift)|reg16`, with default mask `0x70` and header interface bytes `0x3C`/`0x3E`. Playback rate is `clock*freq/32768`.
- Extract the original unsigned bytes for each triggered body; do not use Furnace's XOR-signed body as the MML asset. Deduplicate by instance/start/bytes/loop. Modal played frequency is analysis metadata only: `segaPcm.GetSegaPcmFNum` never reads `PI` base frequency or sample rate. For every hit, derive target delta from `source_clock*source_freq/32768`, then choose note/detune controls against mml2vgm's target `GetSegaPcmFNum` so the rebuilt `target_clock*delta/32768` matches as closely as representable; report residual pitch error.
- Pack bodies into the capped target image compatible with mml2vgm's fixed bank shift/mask. `segaPcm.CmdInstrument` sets `pcmBank=(start>>16)<<1`; its emitted control uses `(pcmBank&0x3f)<<2`, so each 64 KiB target bank increments `pcmBank` by 2 and advances the ROM address by 64 KiB at shift 13. Pad only between bodies with `0x80`, upload with adjacent `PD` chunks of at most 64 KiB, and reference with `PI` on `Z01`–`Z16`/`Zs01`–`Zs16`. `PI` start/end/loop addresses are absolute addresses in this target image; omit loop address for one-shots.
- A body/loop may not silently cross a 64 KiB target bank. Split larger one-shots at bank boundaries into source-timed instruments/notes. For a loop over 64 KiB, bypass `PI` for that voice and emit source-timed direct `y` address/bank/control writes using target-clock-adjusted deltas; record a raw-fallback diagnostic and never truncate the body.
- Preserve cursor-seeking restarts as notes, volume-only/delta rewrites as control points, one-shot/loop selection and direct key-off timing.

Verification gate: exact original ADPCM/SegaPCM regions survive compiled data blocks; Y8950 preimages re-encode byte-for-byte; YM2612 wait clusters retain 11025/7350 Hz distinction; PSG PCM maps to expected 4-bit streams; SegaPCM bank/retrigger/loop cases match canonical register events. Missing ROM prints warnings; loops over 64 KiB record direct-register fallback rather than disappearing.

### Phase 6 — cross-baseline optimization and full verification

Run the same token optimizer and tempo selection over mixed baseline logs without allowing one chip's state to affect another. Validate primary/secondary part naming, two-chip clocks compensated independently, global same-sample scheduling, shared PCM-ID allocation and sample paths containing spaces/Unicode. Measure optimized/unoptimized canonical event equality and report character savings, alias/repeat counts, sample dedup counts and raw-fallback counts.

## Critical files & anchors

- `D:/Projects/Forks/mml2vgm/mml2vgm/Corex64/SourceParser.cs:149-390` — authoritative VGM part prefixes, secondary instances and channel mappings.
- `D:/Projects/Forks/mml2vgm/mml2vgm/Corex64/Information.cs:40-200`, `MMLAnalyze.cs:1005-1080`, `clsVgm.cs:3910-4068` — tempo formula, direct-length limit and global scheduler.
- `D:/Projects/Forks/mml2vgm/mml2vgm/Corex64/clsVgm.cs:1409-1735`, `Common.cs:46-180,394-455`, `chips/{Y8950,YM2608,YM2612,segaPcm}.cs` — `P`/`PD`/`PI` grammar, loader transforms and exact sample layout.
- `D:/Projects/Forks/vgm2151fur/vgm2151fur/{vgm,ym2612dac,ym2608,y8950,segapcm,psg_dac,ssgpcm}.py` — parser and baseline sample algorithms to port without Furnace policy.
- `D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/mvc.cs:19-180` — real headless compiler CLI and `-t+` trace oracle; `mml2vgmCLI/Program.cs` is only a stub.

## Verification

Prerequisites: Python 3.11+, .NET 10 for current `Corex64`, and the existing `D:/Projects/Forks/libvgm/build-mingw/bin/vgm2wav.exe`. Build the real console oracle once, then run unit and external tests from `D:/Projects/Other/vgm2m2vMML`:

```bash
dotnet build D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/mvcx64.csproj -c Release
python -m unittest discover -s tests
python -m unittest discover -s tests -p "oracle_*.py"
```

`tests/oracle.py` locates `MVC` if set, otherwise invokes:

```text
dotnet D:/Projects/Forks/mml2vgm/mml2vgm/mvcx64/bin/Release/net10.0/mvcx64.dll
       -t+ INPUT.mml OUTPUT.vgm
```

It propagates compiler errors and reads `<input-stem>.ti` **beside the input MML** (not beside `OUTPUT.vgm`) to associate output writes with MML source commands. Compiler/data-block oracles skip only when .NET/MVC is unavailable; PCM-render comparisons skip independently when `vgm2wav.exe` is unavailable. Baseline model/parser tests never skip.

Concrete end-to-end fixtures and expected proofs:

1. **SN76489 exact:** key-on at sample 100, pitch change at 137, key-off at 70,000. Exact output reparses to those positions with equivalent period/volume; a valid loop offset points to the same structural command. A header with loop offset/samples both zero emits no `L`, while nonzero loop samples without a valid offset only warns. Musical output has integer `T`, `ClockCount=1920`, no reordered events and onset error ≤ half the selected tick.
2. **OPL family:** one two-op A4 per YM3526/YM3812/Y8950, one OPL3 four-op A4 and one rhythm fixture. Operator fields, 4-op pairing, pitch and rhythm ownership match after compilation. YMF278B FM converts with OPL4 source pitch math; 24 wave key-ons produce the named warning and zero sample assets/tracks.
3. **OPM/OPN:** partial operator key masks, CH3 per-operator pitches and high/low latch transients preserve independent voices. A non-default source clock produces the same audible target pitch despite the constructor's default clock.
4. **Delta-T:** a sparse YM2608 ADPCM-B block at nonzero destination is uploaded with original bytes/address and deduplicated `PI` uses at two rates. The `PI` address preimages reproduce the desired raw start/end registers; a repeat hit instead starts with direct `0xB0`, and a 1-bit-DRAM case uses shift 2. A Y8950 body whose first byte is `0x00` proves the 16-bit preimage path after the 8-bit path fails; its compiled start/end registers decode to the allocated target start and `target_start+original_body_length-1`, excluding padding.
5. **DAC/PSG PCM:** 4/5-sample YM2612 jitter remains one 11025 Hz body while a genuine 7350 Hz use gets another; a shorter read shares the prefix and stops at its source time. A `$93` reverse/stride stream uses normalized bytes, and a looped `$93` stream retriggers at every computed loop boundary. SN/AY preimages produce the intended 4-bit values.
6. **SegaPCM:** a banked body, live-cursor restart and loop compile to the correct chunked target layout. Two rates and a non-default source clock produce the expected target deltas rather than relying on `PI` base frequency. A one-shot larger than 64 KiB is split without silent truncation; an oversized loop uses the direct-register fallback with its original bytes and no truncation; more than 2 MiB of target bodies is a hard budget error.
7. **Mixed optimization:** a multichip looping log with primary+secondary OPM, OPN SSG, SCC+ and SegaPCM compiles in optimized and `--no-optimize` forms to identical canonical events. An exact 16-tick pitch cycle becomes one looping `ARP` definition while a one-value mismatch stays explicit; repeats/aliases reduce text and never move `L` or change state.
8. **Gain/diagnostics/atomicity:** a fixture with main-volume `0x20` doubles gain, an absolute extra-header chip volume replaces the libvgm default and a relative entry multiplies it; resulting channel levels change without altering sample bytes, and out-of-range gain reports its clamp error. Unsupported chips and missing ROM print named warnings and create no phantom notes; `--strict` returns nonzero and leaves no new output. Output paths with spaces/Unicode compile with relative sample assets.

For default-clock exact fixtures, render both files with `D:/Projects/Forks/libvgm/build-mingw/bin/vgm2wav.exe --loops=1 INPUT.vgm OUTPUT.wav`, align at the first semantic key-on to exclude compiler initialization, and require sample-identical PCM through the semantic end after trimming trailing silence. For compensated-clock and musical fixtures, compare canonical pitch/key/sample events and durations rather than demanding identical emulator floats. Run the full external matrix once after Phase 6; each phase's smaller oracle tests run immediately after that phase's final edit.

## Assumptions & contingencies

- The user selected musical timing as default. Auto tempo uses integer BPM 30–300 and falls back to 120 when no lattice is found; exact mode is always available for sample-accurate output.
- YMF278B is intentionally FM-only in this baseline. Its sample channels are warnings, not a reason to invent MultiPCM/OPL4 output or extract unused wave assets.
- Current `Corex64` is authoritative when manuals/examples disagree. If a native command's behavior is unclear, first compile a minimal fixture through `mvcx64 -t+` and implement the observed behavior; do not infer it from SiON/Furnace.
- If mvcx64 is unavailable, finish all pure-Python tests and report compiler/data-block verification as not run. If only vgm2wav is unavailable, still run compiler/data-block tests and report only PCM-render comparison as not run. Never replace either with a text-only claim of success.
