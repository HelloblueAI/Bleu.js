"""
Quantum computing core module.

This module provides core quantum computing functionality.
"""

__version__ = "1.5.181"

from .circuit import QuantumCircuit
from .processor import QuantumProcessor

__all__ = ["QuantumCircuit", "QuantumProcessor"]
