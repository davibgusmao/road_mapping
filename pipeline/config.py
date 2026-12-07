from dataclasses import dataclass, field
from pathlib import Path
import os


@dataclass(frozen=True)
class ViewSpec:
    name: str
    yaw_deg: float
    hfov_deg: float
    # Limites verticais exatos do frustum pinhole (remove teto do veículo e excesso de céu)
    pitch_top_deg: float
    pitch_bottom_deg: float
    width: int = 1280
    height: int = 720

    @property
    def pitch_deg(self) -> float:
        return round((self.pitch_top_deg + self.pitch_bottom_deg) / 2.0, 2)


# Cobertura 360° COMPLETA (ZERO pontos cegos laterais!) calibrada para GoPro Max no teto:
#   front:      [-44°, +44°]
#   right:      [  0°, +80°]
#   side_right: [+65°, +145°]
#   rear:       [+136°, -136°]
#   side_left:  [-145°, -65°]
#   left:       [-80°,   0°]
DEFAULT_VIEWS: tuple[ViewSpec, ...] = (
    ViewSpec(name="front", yaw_deg=0.0, hfov_deg=88.0, pitch_top_deg=16.0, pitch_bottom_deg=-19.5, width=1280, height=720),
    ViewSpec(name="right", yaw_deg=40.0, hfov_deg=80.0, pitch_top_deg=15.0, pitch_bottom_deg=-18.5, width=1280, height=720),
    ViewSpec(name="side_right", yaw_deg=105.0, hfov_deg=80.0, pitch_top_deg=15.0, pitch_bottom_deg=-18.0, width=1280, height=720),
    ViewSpec(name="rear", yaw_deg=180.0, hfov_deg=88.0, pitch_top_deg=16.0, pitch_bottom_deg=-19.5, width=1280, height=720),
    ViewSpec(name="side_left", yaw_deg=-105.0, hfov_deg=80.0, pitch_top_deg=15.0, pitch_bottom_deg=-18.0, width=1280, height=720),
    ViewSpec(name="left", yaw_deg=-40.0, hfov_deg=80.0, pitch_top_deg=15.0, pitch_bottom_deg=-18.5, width=1280, height=720),
)


@dataclass
class PipelineSettings:
    project_root: Path = field(default_factory=lambda: Path(__file__).resolve().parents[1])
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            "postgresql://roadmap:roadmap_dev@localhost:5432/road_mapping",
        )
    )
    qdrant_url: str = field(
        default_factory=lambda: os.getenv("QDRANT_URL", "http://localhost:6333")
    )
    camera_height_m: float = float(os.getenv("CAMERA_HEIGHT_M", "1.7"))

    @property
    def data_dir(self) -> Path:
        return self.project_root / "data"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"


def cv_imread(path: str | Path, flags: int = 1):
    """Lê imagem com suporte a caminhos Unicode (acentos) no Windows."""
    import cv2
    import numpy as np

    p = Path(path)
    if not p.exists():
        return None
    buf = np.fromfile(str(p), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, flags)


def cv_imwrite(path: str | Path, img, params: list[int] | None = None) -> bool:
    """Grava imagem com suporte a caminhos Unicode (acentos) no Windows."""
    import cv2

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix or ".jpg"
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        return False
    buf.tofile(str(p))
    return True
