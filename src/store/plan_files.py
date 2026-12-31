"""Versioned, offline exchange of complete plans. Markdown headings are editable."""
import html
import json
import re
from collections import defaultdict
from pathlib import Path

from ..agent import mapimg
from ..i18n import tr
from . import markers, share_code
from .models import MARKER_TYPES

FORMAT = "WTPlans"
STAMP = "<!-- WTPlans:1 -->"
MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 1000
MAX_ITEMS = 100000
SUFFIXES = ('.md', '.markdown', '.json', '.txt')


def _string(value, *, heading=False):
    if not isinstance(value, str) or '\x00' in value:
        raise ValueError(tr('方案文字格式无效'))
    value.encode('utf8')  # Reject isolated surrogates from escaped JSON strings.
    if heading and (not value.strip() or value != value.strip() or len(value.splitlines()) != 1):
        raise ValueError(tr('地图和方案名称须为单行非空文字'))
    return value


def _list(record, name, limit):
    items = record.get(name, [])
    if not isinstance(items, list) or len(items) > limit:
        raise ValueError(tr('方案字段无效或过长：{0}', name))
    return items


def restore(record):
    """Check raw types before the tolerant local reader can normalize bad data."""
    if not isinstance(record, dict) or not ('markers' in record or 'areas' in record):
        raise ValueError(tr('缺少方案数据'))
    for key in ('scene', 'name'):
        _string(record.get(key), heading=True)
    if 'id' in record:
        _string(record['id'], heading=True)
    tasks = _list(record, 'task_ids', 1000)
    for task in tasks:
        _string(task, heading=True)
    if 'task_id' in record:
        _string(record['task_id'], heading=True)
    for point in _list(record, 'markers', share_code.MAX_POINTS):
        if (not isinstance(point, dict) or not isinstance(point.get('type'), str)
                or point['type'] not in MARKER_TYPES
                or any(type(point.get(k)) not in (int, float) or not 0 <= point[k] <= 1
                       for k in ('cx', 'cy'))):
            raise ValueError(tr('分享码中的标点类型或坐标无效'))
        _string(point.get('id'), heading=True)
        _string(point.get('label', ''))
        _string(point.get('note', ''))
    for link in _list(record, 'paths', share_code.MAX_LINKS):
        if not isinstance(link, dict) or type(link.get('enabled', True)) is not bool:
            raise ValueError(tr('分享码中的连线无效'))
        for key in ('from_id', 'to_id'):
            _string(link.get(key), heading=True)
    plan, = markers.decode_schemes([record])
    for area in plan.areas:
        _string(area.id, heading=True)
    ids = {m.id for m in plan.markers}
    if any(p.from_id not in ids or p.to_id not in ids for p in plan.paths):
        raise ValueError(tr('方案存在找不到端点的连线'))
    return plan


def _loads(text):
    try:
        return json.loads(text)
    except (RecursionError, ValueError) as exc:
        raise ValueError(tr('无法读取方案 JSON：{0}', str(exc)[:100])) from exc


def json_records(text):
    data = _loads(text)
    if isinstance(data, dict):
        if ('format' in data or 'version' in data) and (
                data.get('format') != FORMAT or type(data.get('version')) is not int
                or data['version'] != 1):
            raise ValueError(tr('不支持的方案文件版本'))
        data = data.get('schemes')
    if not isinstance(data, list):
        raise ValueError(tr('方案文件必须包含方案列表'))
    return data


def markdown_records(text):
    """Only read known fenced blocks. Never render HTML or access links."""
    scene = title = fence = ''
    body = []
    blocks = {}
    full = False

    def section():
        if not scene or not title or not blocks or (full and 'wt-plan' not in blocks):
            raise ValueError(tr('Markdown 缺少地图、方案标题或数据块'))
        if 'wt-plan' in blocks:
            record = _loads(blocks['wt-plan'])
            if not isinstance(record, dict):
                raise ValueError(tr('缺少方案数据'))
            return dict(record, scene=scene, name=title), blocks.get('wt')
        return None, blocks['wt']

    for line in text.replace('\r\n', '\n').split('\n'):
        line = line.strip()
        if fence:
            if line == '```':
                if fence in ('wt', 'wt-plan'):
                    if fence in blocks:
                        raise ValueError(tr('Markdown 方案数据块重复'))
                    blocks[fence] = '\n'.join(body)
                fence = ''
                body = []
            else:
                body.append(line)
        elif line.startswith('```'):
            fence = line[3:].strip() or '-'
        elif line.startswith('<!-- WTPlans:'):
            if line != STAMP:
                raise ValueError(tr('不支持的方案文件版本'))
            full = True
        elif line.startswith(('## ', '### ')):
            if title or blocks:
                yield scene, title, *section()
            blocks = {}
            if line.startswith('## '):
                scene, title = html.unescape(line[3:].strip()), ''
            else:
                title = html.unescape(line[4:].strip())
    if fence:
        raise ValueError(tr('Markdown 代码块没有结束'))
    if title or blocks:
        yield scene, title, *section()


def _display(text):
    return re.sub(r'([\\\x60*_\[\]|])', r'\\\1', html.escape(' '.join(text.splitlines())))


def _markdown(root, plans, title):
    groups = defaultdict(list)
    for plan in plans:
        groups[plan.scene].append(plan)
    lines = ['# ' + _display(title), '', STAMP, '',
             tr('{0} 张地图 · {1} 套方案', len(groups), len(plans)), '',
             tr('按地图分组。整理时请保留每套方案的三级标题、分享码和完整数据块。'), '']
    ticks = '`' * 3
    for scene, group in groups.items():
        layouts = mapimg.mission_layouts(root, scene)
        names = {t['id']: t.get('name') or t['id'] for t in layouts if isinstance(t, dict) and t.get('id')}
        lines.extend(['## ' + html.escape(scene), ''])
        for p in group:
            task = ' / '.join(names.get(t, t) for t in p.task_ids) or tr('通用方案')
            lines.extend(['### ' + html.escape(p.name), '', '- ' + _display(task),
                          '- ' + tr('{0} 个标点 · {1} 条连线 · {2} 个区域',
                                     len(p.markers), len(p.paths), len(p.areas)), ''])
            for m in p.markers:
                if m.label and m.note:
                    lines.append('- **' + _display(m.label) + '** · ' + _display(m.note))
            lines.append('')
            if p.markers or p.areas:
                lines.extend([ticks + 'wt', share_code.encode(p), ticks, ''])
            payload = p.to_dict()
            del payload['name'], payload['scene']
            lines.extend(['<details><summary>' + tr('完整方案数据') + '</summary>', '',
                          ticks + 'wt-plan', json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                          ticks, '', '</details>', ''])
    return '\n'.join(lines)


def serialize(root, plans, suffix, title=None):
    if not plans:
        raise ValueError(tr('清单中没有方案'))
    if len(plans) > MAX_ROWS:
        raise ValueError(tr('一次最多导入 1000 条方案'))
    if sum(len(p.markers) + len(p.paths) + len(p.areas) for p in plans) > MAX_ITEMS:
        raise ValueError(tr('标点、连线和区域总数超过 10 万，请分批导入'))
    records = [p.to_dict() for p in plans]
    for record in records:
        restore(record)
    if suffix.lower() == '.json':
        text = json.dumps(dict(format=FORMAT, version=1, schemes=records),
                          ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    elif suffix.lower() in ('.md', '.markdown'):
        text = _markdown(root, plans, title or tr('战术方案合集'))
    else:
        raise ValueError(tr('请使用 .md 或 .json 文件名'))
    data = text.encode('utf8')
    if len(data) > MAX_BYTES:
        raise ValueError(tr('清单总大小不能超过 4 MB'))
    return data


def export_file(root, path, plans, title=None):
    path = Path(path)
    if any(path.resolve().is_relative_to((root / folder).resolve()) for folder in ('schemes', 'maps')):
        raise ValueError(tr('请将文件保存到本地方案库以外的目录'))
    data = serialize(root, plans, path.suffix, title)
    mapimg.atomic_write(path, data)
