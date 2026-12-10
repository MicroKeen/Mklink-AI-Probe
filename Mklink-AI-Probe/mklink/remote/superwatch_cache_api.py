"""Save the retained frontend samples as a replayable capture and an Excel workbook."""
import json
import math
import struct
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, Form, HTTPException, UploadFile
from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from mklink.recording_file import RecordingFile, encoded
from mklink.watch_workspace import recording_layout

router = APIRouter()


def _capture(target, metadata, times, values, boundaries):
    names = metadata.get('names')
    rows = metadata.get('rows')
    origin = metadata.get('originSeconds')
    if (not isinstance(names, list) or not 1 <= len(names) <= 64
            or any(not isinstance(n, str) or not n.strip() or len(n) > 512 or n == '_t' for n in names)
            or len(set(names)) != len(names) or type(rows) is not int or not 1 <= rows <= 1_000_000
            or type(origin) not in (int, float) or not math.isfinite(origin)):
        raise ValueError('Invalid SuperWatch cache dimensions or channels')
    row_struct = struct.Struct(f'<{len(names)}f')
    if (times.size, values.size, boundaries.size) != (rows * 8, rows * row_struct.size, rows):
        raise ValueError('Incomplete SuperWatch cache snapshot')
    workspace = metadata.get('workspace')
    layout = recording_layout(workspace) if isinstance(workspace, dict) else None
    capture = RecordingFile(target, 'superwatch', layout=layout)
    written = 0
    pending_gap = 0
    try:
        for offset in range(0, rows, 2048):
            count = min(2048, rows - offset)
            stamps = struct.iter_unpack('<d', times.file.read(count * 8))
            samples = row_struct.iter_unpack(values.file.read(count * row_struct.size))
            gaps = boundaries.file.read(count)
            for (stamp,), sample, gap in zip(stamps, samples, gaps, strict=True):
                stamp = stamp / 1000 - origin
                if not math.isfinite(stamp) or gap > 7:
                    raise ValueError('Invalid SuperWatch timestamp or continuity marker')
                point = {name: number for name, number in zip(names, sample) if math.isfinite(number)}
                pending_gap |= gap
                if not point:
                    continue
                gap, pending_gap = pending_gap, 0
                point['_t'] = stamp
                line = encoded(point) + b'\n'
                if gap:
                    line = encoded({'event': 'discontinuity', 'reason': gap}) + b'\n' + line
                # MKLOG v1 stores transport flags. Start a block at timing gaps
                # so existing replay readers can detect them from the timestamps.
                if gap & 4 and not gap & 3:
                    capture.flush_block()
                capture.append(line, stamp, values=point, gap=gap & 3)
                written += 1
        if not written:
            raise ValueError('当前缓存没有有效采样 / No samples in the current buffer')
        capture.finish()
    finally:
        capture.stream.close()
    return names, written


@router.post('/api/dash/superwatch/cache/export')
def cache_export(metadata: str = Form(max_length=1_048_576), *, times: UploadFile, values: UploadFile,
                 boundaries: UploadFile):
    from mklink.recording_excel import write_cache_excel
    directory = TemporaryDirectory(prefix='mklink-watch-export-')
    try:
        root = Path(directory.name)
        capture = root / 'SuperWatch.mklog'
        workbook = root / 'SuperWatch.xlsx'
        archive = root / 'SuperWatch.zip'
        settings = json.loads(metadata)
        if not isinstance(settings, dict):
            raise ValueError('Invalid cache metadata')
        names, written = _capture(capture, settings, times, values, boundaries)
        write_cache_excel(capture, workbook, names, time.time())
        with ZipFile(archive, 'x', ZIP_STORED) as bundle:
            for path in (workbook, capture):
                bundle.write(path, path.name)
        return FileResponse(archive, media_type='application/zip', filename=archive.name,
                            headers={'X-MKLink-Samples': str(written)},
                            background=BackgroundTask(directory.cleanup))
    except (ValueError, OverflowError) as exc:
        directory.cleanup()
        raise HTTPException(422, str(exc)) from exc
    except BaseException:
        directory.cleanup()
        raise
