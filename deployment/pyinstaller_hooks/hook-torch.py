"""Fast local torch hook for the CPU delivery runtime.

The stock contrib hook recursively collects optional CUDA/test tooling and can
take indefinitely on the field build image.  Python imports are still traced
by PyInstaller; this hook supplies the native DLLs required by torch itself.
"""

# The package directory itself is shipped as data by uav_insight.spec.
binaries = []
datas = []
hiddenimports = []

# Ultralytics can optionally integrate with TensorBoard.  The field client does
# not train models or write TensorBoard logs; following that optional import
# loads a globally-installed TensorFlow build that is incompatible with the
# packaging interpreter.
excludedimports = [
    "torch.utils.tensorboard",
    "tensorboard",
    "tensorflow",
]
