"""BleuJS.process must not set quantum_enhanced without quantum libraries."""

from __future__ import annotations

import numpy as np

from bleujs.core import BleuJS


def test_quantum_enhanced_false_without_quantum_libraries(monkeypatch):
    """Classical fallback must not report quantum_enhanced=True."""
    from bleujs import quantum as quantum_mod

    monkeypatch.setattr(
        quantum_mod.QuantumFeatureExtractor, "_check_qiskit", lambda self: False
    )
    monkeypatch.setattr(
        quantum_mod.QuantumFeatureExtractor, "_check_pennylane", lambda self: False
    )

    bleu = BleuJS(quantum_mode=True)
    data = np.random.randn(4, 4)
    result = bleu.process(data, quantum_features=True)
    assert result["status"] == "success"
    assert result["quantum_enhanced"] is False
