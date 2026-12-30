"""Regression tests for R3 MCP fixes (H05, H06, H07)."""
from __future__ import annotations

import math
import sys
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parents[1]
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import openvsp_mcp_server  # noqa: E402


def test_h07_parse_polar_keeps_row_with_nonfinite_aux_cols(tmp_path: Path):
    polar = tmp_path / "uav.polar"
    polar.write_text(
        "Surface Integration Forces and Moments -->\n"
        "        Beta    Mach     AoA  Re/1e6   CLtot   CDtot     L/D       E      Ew  CMytot\n"
        "        0.00    0.05    0.00   10.00  0.0000464  0.00922075   0.005     inf     inf  -0.010\n"
        "        0.00    0.05    4.00   10.00  0.372574   0.01555985  23.945   0.812   0.809  -0.045\n"
        "        0.00    0.05    8.00   10.00     nan     0.02500000   0.000   0.700   0.700  -0.080\n",
        encoding="utf-8",
    )
    header, raw_rows = openvsp_mcp_server.parse_polar(polar)
    assert "E" in header
    # Row at AoA=0 must be retained (E/Ew=inf nulled); row at AoA=8 (CLtot=nan) dropped.
    assert [r["AoA"] for r in raw_rows] == [0.0, 4.0]
    assert raw_rows[0]["E"] is None
    assert raw_rows[0]["Ew"] is None
    assert raw_rows[0]["_nonfinite_columns"] == ["E", "Ew"]

    rows = openvsp_mcp_server._normalise_polar_rows(raw_rows)
    assert [r["alpha_deg"] for r in rows] == [0.0, 4.0]
    assert rows[0]["CL"] == 0.0000464
    assert rows[0]["CD"] == 0.00922075
    assert rows[0]["nonfinite_columns"] == ["E", "Ew"]
    assert math.isfinite(rows[0]["LD"])
