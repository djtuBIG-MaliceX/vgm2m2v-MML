"""Chip register decoders implemented in the baseline phases."""

from .psg import extract_sn76489
from .opl import extract_opl
from .opm import extract_ym2151
from .opn import extract_opn
from .ay import extract_ay
from .scc import extract_scc
from .samples import extract_opna_deltat, extract_ym2612_dac
from .y8950 import extract_y8950_deltat
from .sega import extract_segapcm
from .psgpcm import extract_ay_pcm, extract_sn_pcm

__all__ = ["extract_sn76489", "extract_opl", "extract_ym2151", "extract_opn", "extract_ay", "extract_scc", "extract_opna_deltat", "extract_ym2612_dac", "extract_y8950_deltat", "extract_segapcm", "extract_sn_pcm", "extract_ay_pcm"]
