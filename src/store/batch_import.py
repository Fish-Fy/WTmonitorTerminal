"""Review complete plans and legacy codes. Commit checked rows once per map."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import re

from ..agent import mapimg
from ..i18n import tr
from . import markers, share_code, plan_files
from .plan_files import MAX_BYTES, MAX_ROWS, MAX_ITEMS
from .models import Scheme

CODE = re.compile(r"^WT\d+\.")
SEPARATOR = re.compile(r"(?:\t+| {2,})(?:·\s*)?")


@dataclass
class Entry:
    scene: str
    title: str
    plan: Scheme | None = None
    issue: str = ''
    duplicate: bool = False
    code_only: bool = False


def read_files(paths):
    if len(paths) > 64:
        raise ValueError(tr('一次最多选择 64 个方案文件'))
    remaining = MAX_BYTES
    texts = []
    for path in map(Path, paths):
        if path.suffix.lower() not in plan_files.SUFFIXES or not path.is_file():
            raise ValueError(tr('请选择本地 MD、JSON 或 TXT 文件'))
        with path.open('rb') as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError(tr('清单总大小不能超过 4 MB'))
        texts.append(data.decode('utf-8-sig'))
    return texts


def _records(text):
    header = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if CODE.match(line):
            yield header, line
            header = []
        else:
            header.append(line)
    if header:
        yield header, ''


def _geometry(plan):
    # Ignore generated IDs, local notes and transport format (WT1 through WT5).
    try:
        return share_code.encode(plan)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _existing(root, scene):
    path = root / 'schemes' / (mapimg.safe_scene_name(scene) + '.json')
    return markers.read_schemes(path) if path.exists() else []


def _binding(layouts, title):
    matches = [t for t in layouts if t.get('name') == title and t.get('source')]
    sources = {t['source'] for t in matches}
    if len(sources) != 1:
        return []
    return list(dict.fromkeys(t['id'] for t in layouts
                              if t.get('source') in sources and t.get('id')))


def _format(text):
    start = text.lstrip()
    if start.startswith(('{', '[')) and not CODE.search(start.partition('\n')[2].lstrip()):
        return 'json'
    if start.startswith('<!-- WTPlans:') or '```wt' in text or plan_files.STAMP in text:
        return 'md'
    return 'txt'


def _inputs(text):
    kind = _format(text)
    if kind == 'json':
        for record in plan_files.json_records(text):
            if not isinstance(record, dict):
                raise ValueError(tr('缺少方案数据'))
            yield record.get('scene'), record.get('name'), record, None, None
    elif kind == 'md':
        for scene, title, record, code in plan_files.markdown_records(text):
            yield scene, title, record, code, None
    else:
        for header, code in _records(text):
            parts = SEPARATOR.split(header[0], maxsplit=1) if header else []
            scene = parts[0] if parts else ''
            title = parts[1] if len(parts) > 1 else ''
            yield scene, title, None, code, header


def _content(plan, geometry):
    # Full files may intentionally use the same drawing with different tasks or notes.
    return (geometry, plan.name, tuple(sorted(plan.task_ids)),
            tuple((m.cx, m.cy, m.label, m.note) for m in plan.markers))


class _Seen:
    def __init__(self, plans):
        self.geometry, self.content = set(), set()
        for p in plans:
            self.add(p, _geometry(p))

    def add(self, p, geometry):
        self.geometry.add(geometry)
        self.content.add(_content(p, geometry))


def _layouts(root, scene, cache):
    if scene not in cache:
        cache[scene] = mapimg.mission_layouts(root, scene)
    return cache[scene]


def _validate_tasks(plan, layouts):
    if not set(plan.task_ids).issubset(t.get('id') for t in layouts if isinstance(t, dict)):
        raise ValueError(tr('未找到对应任务，已保留原绑定并跳过'))


def review(root, texts):
    if sum(len(t.encode('utf-8')) for t in texts) > MAX_BYTES:
        raise ValueError(tr('清单总大小不能超过 4 MB'))
    maps = {scene for scene, _ in mapimg.list_maps(root)}
    entries, seen, metadata = [], {}, {}
    count = 0
    # Prefer complete records when the same bundle is selected in multiple formats.
    for text in sorted(texts, key=lambda t: _format(t) == 'txt'):
        for scene, title, record, code, header in _inputs(text):
            if len(entries) >= MAX_ROWS:
                raise ValueError(tr('一次最多导入 1000 条方案'))
            if not isinstance(scene, str) or not isinstance(title, str):
                raise ValueError(tr('地图和方案名称须为单行非空文字'))
            row = Entry(scene[:100], title[:160], code_only=record is None)
            entries.append(row)
            if (not title or (record is None and not code)
                    or (header is not None and (not header or len(header) > 2 or len(header[0]) > 512
                        or (len(header) == 2 and not header[1].startswith('【'))))):
                row.issue = tr('缺少地图、标题或分享码')
                continue
            if scene not in maps:
                row.issue = tr('未找到同名地图')
                continue
            try:
                if scene not in seen:
                    seen[scene] = _Seen(_existing(root, scene))
                known = seen[scene]
                plan = plan_files.restore(record) if record is not None else share_code.decode(code, scene)
                count += len(plan.markers) + len(plan.paths) + len(plan.areas)
                if count > MAX_ITEMS:
                    break
                key = share_code.encode(plan) if plan.markers or plan.areas else None
                if record is not None:
                    if code is not None and key != share_code.encode(share_code.decode(code, scene)):
                        raise ValueError(tr('分享码与完整方案数据不一致'))
                    if plan.task_ids:
                        _validate_tasks(plan, _layouts(root, scene, metadata))
                    row.duplicate = _content(plan, key) in known.content
                else:
                    row.duplicate = key in known.geometry
                if row.duplicate:
                    continue
                if header and len(header) == 2:
                    task = SEPARATOR.split(header[1], maxsplit=1)[0]
                    plan.task_ids = _binding(_layouts(root, scene, metadata), task)
                    if not plan.task_ids:
                        row.issue = tr('任务布局无法唯一匹配')
                        continue
                    title = '绕侧走线 · ' + title
                elif header and re.fullmatch(r'\d+ 处狙位', title):
                    title = '狙击点总览 · ' + title
                if record is None:
                    row.title = plan.name = title[:160]
                row.plan = plan
                known.add(plan, key)
            except (OSError, ValueError, RecursionError, TypeError, OverflowError) as exc:
                row.issue = str(exc)[:180]
        if count > MAX_ITEMS:
            raise ValueError(tr('标点、连线和区域总数超过 10 万，请分批导入'))
    if not entries:
        raise ValueError(tr('清单中没有方案'))
    return entries


@mapimg.synchronized
def append_selected(root, plans, *, code_only=()):
    """Recheck after preview. Commit each map atomically and report any failures."""
    groups = defaultdict(list)
    for plan in plans:
        groups[plan.scene].append(plan)
    added, failures, metadata = {}, {}, {}
    available = {name for name, _ in mapimg.list_maps(root)}
    for scene, candidates in groups.items():
        try:
            if scene not in available:
                raise ValueError(tr('未找到同名地图'))
            current = _existing(root, scene)
            known = _Seen(current)
            ids = {p.id for p in current}
            fresh = []
            for plan in candidates:
                key = share_code.encode(plan) if plan.markers or plan.areas else None
                if (id(plan) in code_only and key in known.geometry) or _content(plan, key) in known.content:
                    continue
                if plan.task_ids:
                    _validate_tasks(plan, _layouts(root, scene, metadata))
                if plan.id in ids:
                    plan.id = Scheme.fresh(scene).id
                ids.add(plan.id)
                fresh.append(plan)
                known.add(plan, key)
            if fresh:
                markers.save_schemes(root, scene, [*current, *fresh])
                added[scene] = fresh
        except (ValueError, OSError) as exc:
            failures[scene] = str(exc)
    return added, failures


@mapimg.synchronized
def library_snapshot(root, scene, active):
    plans = []
    for name, _ in mapimg.list_maps(root):
        plans.extend(active if name == scene else _existing(root, name))
    return plans
