"""CPU wheel: the Python extension embeds ORT; the C API DLL is separate."""

from PyInstaller.utils.hooks import collect_dynamic_libs

# Let import analysis collect the Python binding, not the SDK or sample models.
binaries = collect_dynamic_libs(
    "onnxruntime", search_patterns=["onnxruntime_providers_shared.dll"]
)
