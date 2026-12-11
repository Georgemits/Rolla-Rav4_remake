"""Fuel estimate: MAF if available, else speed-density."""
from __future__ import annotations

DISPLACEMENT_L = 1.398
VE_DEFAULT = 0.80
AFR = 14.7
DENSITY_G_PER_L = 745.0  # petrol 0.745 kg/L


def maf_estimate(maf_gs: float | None, map_kpa: float | None, rpm: float | None, iat_c: float | None,
                 ve: float = VE_DEFAULT) -> float | None:
    """Air mass flow in g/s: the MAF reading, or MAF ≈ (MAP·VE·1.398·rpm/120·28.97)/(8.314·(IAT+273.15))."""
    if maf_gs is not None:
        return maf_gs
    if map_kpa is None or rpm is None or iat_c is None:
        return None
    return (map_kpa * ve * DISPLACEMENT_L * rpm / 120 * 28.97) / (8.314 * (iat_c + 273.15))


def fuel_litres_per_s(maf_gs: float) -> float:
    return maf_gs / AFR / DENSITY_G_PER_L
