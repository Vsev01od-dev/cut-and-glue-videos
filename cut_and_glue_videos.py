import json
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

# Программа для автоматической нарезки и склеивания фрагментов нескольких видео

# ====================== USER CONFIG ======================
# Где лежат исходные эпизоды (MKV с видео/аудио)
SOURCES_DIR = Path(r"")  # папка с файлами, напр. UP_E090.mkv и т.п.

# Куда складывать временные вырезанные отрезки и итоговый файл
WORK_DIR    = Path(r"")
OUTPUT_FILE = Path(r"")

# Какую аудиодорожку сохранять (без перекодирования):
# Вариант 1: AUDIO_LANG = "rus" → брать первую дорожку с тегом языка "rus"
# Вариант 2: AUDIO_INDEX = 0 → принудительно взять дорожку с индексом 0 (независимо от языка)
AUDIO_LANG: Optional[str] = "rus"
AUDIO_INDEX: Optional[int] = None  # None → пытаться по языку

# Сегменты для вырезки (без перекодирования)
# file может быть абсолютным путём или именем файла из SOURCES_DIR
# Время: "ЧЧ:ММ:СС.мс" или "SS.mmm"
SEGMENTS = [
    {"file": "71.mkv", "start": "00:19:55.000", "end": "00:21:04.000"},
    {"file": "72.mkv", "start": "00:10:18.500", "end": "00:14:23.000"},
    {"file": "72.mkv", "start": "00:18:37.500", "end": "00:20:04.000"},
    {"file": "73.mkv", "start": "00:00:00.000", "end": "00:01:06.000"},
    {"file": "105.mkv", "start": "00:02:03.000", "end": "00:03:30.000"},
    {"file": "73.mkv", "start": "00:04:28.500", "end": "00:05:13.000"},
    {"file": "73.mkv", "start": "00:11:27.000", "end": "00:17:17.800"},
]

# Если True — добавлять и субтитры (первую дорожку субтитров как есть)
# Важно: у всех сегментов должен быть одинаковый набор дорожек/кодеков.
INCLUDE_SUBS = False
# =========================================================



@dataclass
class ProbeAudio:
    # Контейнер для описания аудиотрека
    index: int
    language: Optional[str]
    title: Optional[str]

# Запускает внешнюю команду (ffmpeg/ffprobe и т.п.), печатает её,
# возвращает CompletedProcess. Если check=True и код возврата != 0 — кидает исключение.
def run(cmd, check=True):
    print(">>", " ".join(shlex.quote(c) for c in cmd))
    p = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace"
    )
    if p.returncode != 0:
        print("STDOUT:\n", p.stdout)
        print("STDERR:\n", p.stderr, file=sys.stderr)
        if check:
            raise subprocess.CalledProcessError(p.returncode, cmd, p.stdout, p.stderr)
    return p

# Проверка наличия ffprobe/ffmpeg в PATH. Возвращает имена бинарников.
def ensure_fftools() -> Tuple[str, str]:
    run(["ffprobe", "-version"])
    run(["ffmpeg", "-version"])
    return "ffprobe", "ffmpeg"

# Перевод строкового таймкода ("ЧЧ:ММ:СС.мс") в секунды (float)
def to_seconds(ts: str) -> float:
    if ":" not in ts:
        return float(ts)
    parts = ts.split(":")
    parts = [float(p) for p in parts]
    # дополняем до формата Ч:М:С
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


 """
    Выбор аудиодорожки: если задан force_index — возвращаем его.
    Иначе через ffprobe читаем все аудиопотоки и ищем первый с языком prefer_lang.
    Если не нашли — берём первый по порядку.
    """
def pick_audio_track(ffprobe: str, path: Path, prefer_lang: Optional[str], force_index: Optional[int]) -> int:
    if force_index is not None:
        return force_index
    proc = run([ffprobe, "-v", "error", "-select_streams", "a",
                "-show_entries", "stream=index:stream_tags=language,title",
                "-of", "json", str(path)])
    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    if prefer_lang:
        for s in streams:
            tags = s.get("tags") or {}
            lang = (tags.get("language") or "").lower()
            if lang.startswith(prefer_lang.lower()):
                return int(s["index"])
    if streams:
        return int(streams[0]["index"])
    raise RuntimeError(f"No audio streams found in {path}")


# Проверяем наличие хотя бы одной дорожки субтитров.
def has_subs(ffprobe: str, path: Path) -> bool:
    proc = run([ffprobe, "-v", "error", "-select_streams", "s",
                "-show_entries", "stream=index", "-of", "csv=p=0", str(path)], check=False)
    return bool(proc.stdout.strip())


 """
    Вырезает сегмент из исходного файла БЕЗ перекодирования:
      -ss <start> -t <dur>
      -map 0:v:0 → видео
      -map 0:<audio_idx> → выбранная аудио
      (+ опционально 0:s:0 → субтитры)
    Выставляем:
      -avoid_negative_ts make_zero, -reset_timestamps 1 — чтобы таймстампы в сегменте начинались с нуля.
    """
def extract_segment(ffmpeg: str, src: Path, start: float, dur: float, out_path: Path,
                    audio_idx: int, include_subs: bool) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
           "-map", "0:v:0", "-map", f"0:{audio_idx}"]

    if include_subs and has_subs("ffprobe", src):
        cmd += ["-map", "0:s:0"]
    cmd += ["-c", "copy",
            "-avoid_negative_ts", "make_zero",
            "-reset_timestamps", "1",
            str(out_path)]
    run(cmd)


# Склеивает сегменты через concat demuxer (список файлов).
# Все сегменты должны иметь одинаковые потоки/кодеки/порядок дорожек.
def concat_segments(ffmpeg: str, seg_files: List[Path], out_path: Path) -> None:
    lst = out_path.with_suffix(".concat.txt")
    with lst.open("w", encoding="utf-8") as f:
        for p in seg_files:
            # as_posix() — чтобы в списке были прямые слеши (для ffmpeg это безопаснее)
            f.write(f"file '{p.as_posix()}'\n")
    cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_path)]
    run(cmd)


def main():
    # Проверим инструменты
    ffprobe, ffmpeg = ensure_fftools()

    # Проверка конфигурации
    if not SEGMENTS:
        print("Please fill SEGMENTS config at top of the script.", file=sys.stderr)
        sys.exit(2)

    # Папка для временных сегментов
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    seg_paths: List[Path] = []
    for i, seg in enumerate(SEGMENTS, 1):
        # Определяем путь к источнику
        src_val = seg["file"]
        src = Path(src_val)
        if not src.is_absolute():
            src = SOURCES_DIR / src
        if not src.exists():
            raise FileNotFoundError(f"Source not found: {src}")

        # Парсим времена и проверяем валидность
        start_s = to_seconds(seg["start"])
        end_s   = to_seconds(seg["end"])
        if end_s <= start_s:
            raise ValueError(f"Bad segment times for {src.name}: end <= start")

        dur = end_s - start_s
        
        # Выбираем нужную аудиодорожку (по языку или индексу)
        aidx = pick_audio_track(ffprobe, src, AUDIO_LANG, AUDIO_INDEX)

        # Выбираем нужную аудиодорожку (по языку или индексу)
        out_seg = WORK_DIR / f"seg_{i:03d}.mkv"
        print(f"Extracting {src.name} [{start_s:.3f}..{end_s:.3f}] -> {out_seg.name} (audio idx {aidx})")

        # Вырезаем сегмент без перекодирования
        extract_segment(ffmpeg, src, start_s, dur, out_seg, aidx, INCLUDE_SUBS)

        # Мини-проверка успешности
        if not out_seg.exists() or out_seg.stat().st_size == 0:
            raise RuntimeError(f"Segment not created: {out_seg}")
        seg_paths.append(out_seg)

    # Создаём папку под итоговый файл и склеиваем сегменты
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    concat_segments(ffmpeg, seg_paths, OUTPUT_FILE)

    print("\nDone.")
    print(f"Output: {OUTPUT_FILE}")

if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        # Если упали на внешней команде — печатаем stdout/stderr и выходим кодом 3
        print("Command failed:", e, file=sys.stderr)
        print("STDOUT:", e.stdout)
        print("STDERR:", e.stderr, file=sys.stderr)
        sys.exit(3)
    except Exception as e:
        # Любая другая ошибка — код 4
        print("Error:", e, file=sys.stderr)
        sys.exit(4)

