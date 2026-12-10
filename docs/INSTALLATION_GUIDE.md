# 🚀 Bleu.js Installation Guide

## 📋 System Requirements

- **Python**: 3.11 or higher
- **RAM**: 4GB minimum (8GB recommended)
- **Storage**: 2GB free space
- **OS**: Linux, macOS, or Windows

## 🎯 Installation Options

Published extras are declared in `pyproject.toml` (`[tool.poetry.extras]`). The version users install is the `version` field there (`1.5.180`), which matches `src/bleujs/__init__.py`. There is no `bleu-js[dev]` extra.

### **Option 1: Basic Installation (Recommended for New Users)**

```bash
pip install bleu-js
```

**What's included:**

- API client (`bleujs.api_client.BleuAPIClient`)
- CLI (`bleu` / `bleujs`)
- Core `BleuJS` helpers

### **Option 2: ML (`bleu-js[ml]`)**

```bash
pip install "bleu-js[ml]"
```

Pandas, scikit-learn, and XGBoost.

### **Option 3: Quantum (`bleu-js[quantum]`)**

```bash
pip install "bleu-js[quantum]"
```

Qiskit, Qiskit Aer, and PennyLane. `bleu quantum teleport` needs this extra.

### **Option 4: Deep learning (`bleu-js[deep]`)**

```bash
pip install "bleu-js[deep]"
```

PyTorch, TensorFlow, Keras, and SHAP.

### **Option 5: IBM Quantum (`bleu-js[ibm]`)**

```bash
pip install "bleu-js[quantum,ibm]"
```

`qiskit-ibm-runtime`, used with the quantum extra for `bleu quantum teleport --ibm`.

### **Option 6: Server dependencies (`bleu-js[server]`)**

```bash
pip install "bleu-js[server]"
```

This installs FastAPI, Uvicorn, SQLAlchemy, Alembic, and the other server libraries. It does not install the self-hosted app. Clone this repository and run `pip install -e ".[server]"` to start `python main.py`.

### **Option 7: Full stack and CI**

```bash
pip install "bleu-js[all]"     # ml, quantum, deep, ibm, server, gpu
pip install -e ".[ci]"         # contributor tests; not an end-user extra
```

### **Option 8: Development from a clone**

```bash
git clone https://github.com/HelloblueAI/Bleu.js.git
cd Bleu.js
python -m venv .venv && source .venv/bin/activate
pip install -e .                  # SDK + CLI
pip install -e ".[ci]"            # tests; see CONTRIBUTING.md
```

## 🔧 Troubleshooting

### **Common Issues and Solutions**

#### **1. Dependency Resolution Errors**

**Problem:**

```
error: resolution-too-deep
× Dependency resolution exceeded maximum depth
```

**Solution:**

```bash
# Install with constraints
pip install "bleu-js[ml]" --constraint requirements-basic.txt

# Or use a virtual environment
python3 -m venv .venv
source .venv/bin/activate
pip install bleu-js
```

#### **2. NumPy Version Conflicts**

**Problem:**

```
numpy version conflicts with quantum libraries
```

**Solution:**

```bash
# Install with specific NumPy version
pip install "numpy>=1.24.3,<2.0.0"
pip install "bleu-js[quantum]"
```

#### **3. Memory Issues**

**Problem:**

```
Out of memory errors during installation
```

**Solution:**

```bash
# Install with reduced memory usage
pip install --no-cache-dir bleu-js

# Or install in smaller chunks
pip install bleu-js --no-deps
pip install -r requirements-basic.txt
```

#### **4. GPU Compatibility**

**Problem:**

```
CUDA/GPU compatibility issues
```

**Solution:**

```bash
# Install CPU-only versions
pip install "tensorflow-cpu>=2.16.2"
pip install "bleu-js[ml]"
```

## ✅ Verification

### **Test Basic Installation**

```bash
python -c "import bleujs; print('Bleu.js', bleujs.__version__)"
bleu version
bleu health
```

### **Test ML Features**

```python
# Test TensorFlow
import tensorflow as tf
print(f"TensorFlow version: {tf.__version__}")

# Test PyTorch
import torch
print(f"PyTorch version: {torch.__version__}")
```

### **Test Quantum Features**

```python
import qiskit
print(f"Qiskit version: {qiskit.__version__}")
```

## 📦 Package Structure

Extras below are the ones `pip` accepts for the published package. There is no `[dev]` or `[monitoring]` extra. Contributor lint tools are in `requirements-dev.txt` after `pip install -e ".[ci]"`.

### **Core (`bleu-js`)**

- API client and CLI

### **`bleu-js[ml]`**

- pandas, scikit-learn, xgboost

### **`bleu-js[quantum]`**

- qiskit, qiskit-aer, pennylane

### **`bleu-js[deep]`**

- torch, tensorflow, keras, shap

### **`bleu-js[ibm]`**

- qiskit-ibm-runtime

### **`bleu-js[server]`**

- FastAPI and database dependencies only. The app is this git repository.

### **`bleu-js[all]` and `bleu-js[ci]`**

- `[all]` combines the optional stacks, including GPU (`gputil`)
- `[ci]` is the contributor install and omits `gputil`

## 🚀 Quick Start Examples

### **Basic Usage**

```python
from bleujs.api_client import BleuAPIClient

client = BleuAPIClient()  # reads BLEUJS_API_KEY
print(client.chat([{"role": "user", "content": "Hello"}]).content)
```

### **ML Usage** (`bleu-js[ml]`)

```python
from bleujs.ml import HybridTrainer
```

### **Quantum Usage** (`bleu-js[quantum]`)

```bash
bleu quantum teleport
```

## 📞 Support

### **Getting Help**

1. **Documentation**: Check the main README.md
2. **Issues**: Report on GitHub Issues
3. **Discussions**: Use GitHub Discussions
4. **Email**: support@helloblue.ai

### **Common Commands**

```bash
# Check installed packages
pip list | grep bleu

# Update to latest version
pip install --upgrade bleu-js

# Uninstall
pip uninstall bleu-js

# Check for conflicts
pip check
```

## 🎯 Best Practices

### **For Production**

1. **Use virtual environments**
2. **Pin dependency versions**
3. **Test thoroughly before deployment**
4. **Monitor resource usage**

### **For Development**

1. **Install with dev dependencies**
2. **Use code formatting tools**
3. **Run tests regularly**
4. **Follow contribution guidelines**

### **For Research**

1. **Install quantum features**
2. **Use Jupyter notebooks**
3. **Experiment with different configurations**
4. **Document your findings**

---

**Happy coding with Bleu.js! 🚀**
