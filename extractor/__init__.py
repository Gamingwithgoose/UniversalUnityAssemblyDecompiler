"""Universal Unity extraction helpers.

Stages:
  detect      -- classify a game folder (Mono / IL2CPP / containers / bundles)
  containers  -- unpack archives that hide the Unity data (zip/apk/obb/cpk/...)
  glb_export  -- skinned GLB models with materials and legacy animations
"""

__all__ = ["detect", "containers", "glb_export"]
__version__ = "1.1.0"
