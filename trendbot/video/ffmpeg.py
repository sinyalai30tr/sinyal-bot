"""ffmpeg yolunu bulur. Sistemde yoksa `imageio-ffmpeg` paketinin içindekini kullanır
(Windows'ta ayrıca ffmpeg kurmaya gerek kalmaz)."""
from __future__ import annotations

import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("ffmpeg bulunamadı. `pip install imageio-ffmpeg` çalıştır.") from e


def to_wav(src: Path, dst: Path, sr: int = 44100) -> Path:
    """Herhangi bir ses dosyasını mono WAV'a çevirir."""
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src),
                    "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(dst)], check=True)
    return dst


def make_cover(mp4: Path, log=print, at: float = 1.2) -> Path | None:
    """Kapak resmi: hook sahnesinden bir kare (YouTube/Instagram'da videonun kapağı olur).
    Böylece kanal sayfasında son kare ("Takip et") yerine dikkat çeken ilk başlık görünür."""
    out = mp4.with_suffix(".jpg")
    try:
        subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-y", "-ss", str(at), "-i", str(mp4),
                        "-frames:v", "1", "-q:v", "3", str(out)], check=True, timeout=60)
        return out if out.exists() else None
    except Exception as e:  # noqa: BLE001 - kapak olmasa da video paylaşılabilir
        log(f"  [UYARI] Kapak resmi çıkarılamadı: {e}")
        return None
