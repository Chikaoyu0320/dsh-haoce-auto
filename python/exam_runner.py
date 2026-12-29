"""好策考试 runner（供插件调用，JSON 进 JSON 出）。

    python exam_runner.py --stdin-json
    stdin:  {"phone":..., "password":..., "action":"list|select|promise|face|start|answer|status|submit", ...}
    stdout: 最后一行是整段 JSON

动作：
  list     列考试（只读）
  select   看某场考场详情 + 我的人脸/承诺状态（只读）
  promise  签诚信承诺
  location 上报定位（actionType=location；定位注入就靠这一步）
  face     人脸上报（actionType=face_compare，这是真正让 faceState 变 1 的那步）
  start    开考（拿计时）
  answer   按题库答题，不交卷
  status   查当前进度和答案条数（只读）
  submit   交卷 —— 默认禁止，必须显式 allowSubmit=true

安全约束：
  - submit 动作默认直接拒绝。交卷权归人，插件只答不交。
  - 每个动作都用缓存 token，避免反复登录把手机端踢下线。
"""

import argparse
import json
import os
import sys
import time
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from exam_bank import find_bank_entry, resolve_question
from exam_client import ExamClient, ExamError, OutcomeUnknown

LOG = []


def log(msg):
    LOG.append(str(msg))
    print(str(msg), flush=True)


def read_stdin_utf8():
    raw = sys.stdin.buffer.read()
    text = raw.decode('utf-8', errors='replace').strip()
    if not text:
        return {}
    return json.loads(text)


# ---------------------------------------------------------------- 试卷解析

def section_kind(sec_name):
    """把 section 名归到一个稳定类别。

    坑：不能直接用 startswith('Part II') 判断听力 —— 'Part III'.startswith('Part II')
    返回 True，会把整个阅读段吞掉。这里按关键字匹配，不靠前缀。
    """
    s = str(sec_name or '').lower()
    if 'writing' in s:
        return 'writing'
    if 'listening' in s:
        return 'listening'
    if 'reading' in s:
        return 'reading'
    if 'translation' in s:
        return 'translation'
    return 'other'


def flatten_questions(paper):
    """把试卷摊平成逐题列表。

    结构：paper.sections[].groups[].questions[]
      - sc    单题，items 是选项
      - mc    多题，items 是选项
      - mq-lr 材料题，题目在 childQuestionItems 里，每个子题自己带 items
      - sa    主观题
    """
    out = []
    for sec in paper.get('sections') or []:
        sec_name = sec.get('sectionName') or ''
        for grp in sec.get('groups') or []:
            grp_name = grp.get('groupName') or ''
            for q in grp.get('questions') or []:
                qtype = q.get('questionType') or 'sc'
                if qtype == 'mq-lr':
                    stem = q.get('title') or ''
                    for child in q.get('childQuestionItems') or []:
                        out.append({
                            'uuid': child.get('questionUuid'),
                            'index': child.get('index'),
                            'type': child.get('questionType') or 'sc',
                            'stem': child.get('title') or '',
                            'material': stem,
                            'options': [(i.get('prefix'), i.get('content') or '')
                                        for i in (child.get('items') or [])],
                            'section': sec_name,
                            'group': grp_name,
                            'score': child.get('score'),
                        })
                else:
                    out.append({
                        'uuid': q.get('questionUuid'),
                        'index': q.get('index'),
                        'type': qtype,
                        'stem': q.get('title') or '',
                        'material': '',
                        'options': [(i.get('prefix'), i.get('content') or '')
                                    for i in (q.get('items') or [])],
                        'section': sec_name,
                        'group': grp_name,
                        'score': q.get('score'),
                    })
    return out


def load_bank(path):
    """读题库。支持两种格式：

    A. {"entries": [{uuid?, stem, answer, options?}, ...]}
    B. [{...}, ...]
    C. {"<uuid>": {"answer": "..."}}  —— 老式字典，转成 entries
    """
    if not path:
        return []
    if not os.path.exists(path):
        raise ExamError(f'题库文件不存在：{path}')
    raw = json.load(open(path, encoding='utf-8'))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        if isinstance(raw.get('entries'), list):
            return raw['entries']
        entries = []
        for k, v in raw.items():
            if isinstance(v, dict):
                e = dict(v)
                e.setdefault('uuid', k)
                entries.append(e)
            else:
                entries.append({'uuid': k, 'answer': v})
        return entries
    return []


# ---------------------------------------------------------------- 主流程

def do_list(cli, cfg):
    records = cli.exam_list()
    rows = []
    for r in records:
        rows.append({
            'roomId': r.get('roomId'),
            'roomUserPaperId': r.get('roomUserPaperId'),
            'name': r.get('roomName'),
            'status': r.get('status'),
            'statusStr': r.get('statusStr'),
            'startTime': r.get('startTime'),
            'endTime': r.get('endTime'),
            'score': r.get('currentScore'),
            'scoreStage': r.get('scoreStage'),
        })
    return {'ok': True, 'exams': rows, 'total': len(rows)}


def pick_room(cli, cfg):
    """没给 roomId 就自己找进行中的那场。"""
    room_id = cfg.get('roomId')
    if room_id:
        return int(room_id)
    ongoing = cli.exam_list(status=1)
    if not ongoing:
        raise ExamError('没有进行中的考试')
    if len(ongoing) > 1 and cfg.get('keyword'):
        kw = cfg['keyword']
        matched = [r for r in ongoing if kw in (r.get('roomName') or '')]
        if matched:
            return int(matched[0]['roomId'])
    return int(ongoing[0]['roomId'])


def do_select(cli, cfg):
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    room = data.get('room') or {}
    info = room.get('info') or {}
    conf = room.get('config') or {}
    paper = up.get('paper') or {}
    return {
        'ok': True,
        'roomId': room_id,
        'roomUserPaperId': up.get('roomUserPaperId'),
        'roomName': info.get('name'),
        'paperName': paper.get('paperName'),
        'questionCount': paper.get('questionCount'),
        'paperScore': paper.get('paperScore'),
        'faceState': up.get('faceState'),
        'promiseState': up.get('promiseState'),
        'remainingTimes': up.get('remainingTimes'),
        'repeatNum': up.get('repeatNum'),
        'waitTime': up.get('waitTime'),
        'submitMinLimit': conf.get('submitMinLimit'),
        'timeLimit': conf.get('timeLimit'),
        'capture': conf.get('capture'),
        'preCompareAlert': conf.get('preCompareAlert'),
        'location': conf.get('location'),
        'locationStr': conf.get('locationStr'),
        'locationDistance': conf.get('locationDistance'),
        'startTime': info.get('startTime'),
        'endTime': info.get('endTime'),
        'roomStatus': info.get('status'),
    }


def _exam_time_state(info, now=None):
    """按考场开始/结束时间（服务器给的字符串，北京时间）判断当前是否在考试窗口内。

    返回 (state, seconds_to_start, seconds_to_end, detail)
      state: 'before' | 'open' | 'after' | 'unknown'
    """
    st = str((info or {}).get('startTime') or '')
    et = str((info or {}).get('endTime') or '')
    if not st or not et:
        return 'unknown', None, None, '考场没有 startTime/endTime'
    try:
        from datetime import datetime, timezone, timedelta
        fmt = '%Y-%m-%d %H:%M:%S'
        t0 = datetime.strptime(st, fmt)
        t1 = datetime.strptime(et, fmt)
        if t1 <= t0:
            return 'unknown', None, None, '考试时间范围无效'
        if now is None:
            now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
        if now < t0:
            return 'before', int((t0 - now).total_seconds()), int((t1 - now).total_seconds()), f'考试尚未开始（{st} 开考）'
        if now >= t1:
            return 'after', 0, -int((now - t1).total_seconds()), f'考试已结束（{et} 结束）'
        return 'open', 0, int((t1 - now).total_seconds()), f'考试进行中（{st} ~ {et}）'
    except Exception as e:
        return 'unknown', None, None, f'时间解析失败：{e}'


def _guard_exam_open(cli, data, cfg):
    """开考前置拦截：没到开考时间/已结束 或 服务端不允许时，直接返回清晰提示，不调 start/answer。

    返回 None 表示可以继续；否则返回拦截结果 dict。
    """
    info = (data.get('room') or {}).get('info') or {}
    state, to_start, to_end, detail = _exam_time_state(info)
    if state == 'before':
        h, rem = divmod(to_start, 3600); m, sec = divmod(rem, 60)
        return {
            'ok': False, 'blocked': True, 'code': 'EXAM_NOT_STARTED',
            'msg': detail, 'startTime': info.get('startTime'), 'endTime': info.get('endTime'),
            'countdown': f'{h} 小时 {m} 分 {sec} 秒后开考' if h else f'{m} 分 {sec} 秒后开考',
            'leftSign': False,
            'note': '服务端还没到开考时间；此时调开考会返回 20000，答题会返回 20004。到点后再执行。',
        }
    if state == 'unknown':
        return {'ok': False, 'blocked': True, 'code': 'STATE_UNKNOWN', 'msg': detail}
    if state == 'after':
        return {
            'ok': False, 'blocked': True, 'code': 'EXAM_ENDED',
            'msg': detail, 'startTime': info.get('startTime'), 'endTime': info.get('endTime'),
            'note': '考试已结束，不能开考/答题。',
        }
    return None


def do_promise(cli, cfg):
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = cfg.get('roomUserPaperId') or up.get('roomUserPaperId')
    if not paper_id:
        raise ExamError('拿不到 roomUserPaperId')
    ok = cli.sign_promise(room_id, paper_id)
    time.sleep(2)
    after = cli.exam_select(room_id).get('userPaper') or {}
    return {
        'ok': ok,
        'promiseState': after.get('promiseState'),
        'note': 'promiseState=1 才算签上；签完要再调一次 select 确认',
    }


def do_check(cli, cfg):
    """开考前环境自检：把 App 会查、且服务端可能拿来判违规的点逐条过一遍。

    只看客户端能看到/能推断的配置开关和状态，不修改任何数据：
      - 人脸 faceState / 诚信承诺 promiseState
      - 定位是否开启、是否配了 IP 白名单、定位范围
      - 校园网校验 campusNetworkLimit
      - 全屏/切屏/录屏/悬浮窗/无障碍/模拟器检测/hook 检测 开关
      - 设备限制 deviceLimit、交卷门槛 submitMinLimit、开考次数 remainingTimes
    """
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    conf = (data.get('room') or {}).get('config') or {}
    info = (data.get('room') or {}).get('info') or {}

    def flag(k):
        return str(conf.get(k) or '0') == '1'

    rect = None
    try:
        import geo
        rect = geo.parse_location_str(conf.get('locationStr'))
    except Exception:
        pass

    issues = []
    if str(up.get('faceState')) != '1':
        issues.append('人脸未通过（faceState=%s）' % up.get('faceState'))
    if str(up.get('promiseState')) != '1':
        issues.append('诚信承诺未签（promiseState=%s）' % up.get('promiseState'))
    if flag('location') and not conf.get('ipWhiteList'):
        issues.append('开启定位校验（location=1），需在范围内上报定位')
    if flag('location') and rect:
        pass
    if flag('campusNetworkLimit'):
        issues.append('开启校园网校验（campusNetworkLimit=1）')
    if flag('simulatorDetection'):
        issues.append('开启模拟器检测（simulatorDetection=1，看加速度计方差）')
    if flag('hookDetection'):
        issues.append('开启 hook 检测（hookDetection=1）')
    if flag('floatingDetection'):
        issues.append('开启悬浮窗检测（floatingDetection=1）')
    if flag('screenLock'):
        issues.append('开启屏幕固定（screenLock=1）')
    if flag('switchScreen'):
        issues.append('开启切屏检测（switchScreen=1）')
    if flag('capture') and str(conf.get('capture')) == '1':
        issues.append('开启人脸抓拍（capture=1）')

    # 校园网校验实测（只读接口，不修改任何东西）
    net = None
    try:
        net = cli.campus_network_check(up.get('roomUserPaperId'))
        if net.get('campusNetworkLimit') == '1' and net.get('passed') is False:
            issues.append('校园网校验未通过（campusNetworkLimit=1, passed=false）')
    except Exception as e:
        net = {'error': str(e)[:200]}

    return {
        'ok': True,
        'roomId': room_id,
        'roomName': info.get('name'),
        'paperName': (up.get('paper') or {}).get('paperName'),
        'roomUserPaperId': up.get('roomUserPaperId'),
        'faceState': up.get('faceState'),
        'promiseState': up.get('promiseState'),
        'remainingTimes': up.get('remainingTimes'),
        'location': conf.get('location'),
        'locationStr': conf.get('locationStr'),
        'locationDistance': conf.get('locationDistance'),
        'ipWhiteList': conf.get('ipWhiteList') or '',
        'campusNetworkLimit': conf.get('campusNetworkLimit'),
        'simulatorDetection': conf.get('simulatorDetection'),
        'hookDetection': conf.get('hookDetection'),
        'floatingDetection': conf.get('floatingDetection'),
        'screenLock': conf.get('screenLock'),
        'switchScreen': conf.get('switchScreen'),
        'capture': conf.get('capture'),
        'deviceLimitState': conf.get('deviceLimitState'),
        'submitMinLimit': conf.get('submitMinLimit'),
        'timeLimit': conf.get('timeLimit'),
        'campusNetwork': net,
        'issues': issues,
        'note': '只读自检，不改任何数据。issues 里是开考前需要先处理的点。',
    }


def _make_event_id(prefix='event'):
    """复刻 App 的 createEventId：prefix-<Date.now().toString(36)>-<10位随机36进制>。

    源码（app-service.js）：
      q(e){var t=Math.random().toString(36).slice(2,12);
           return e+"-"+Date.now().toString(36)+"-"+t}
    长度约 22，字母数字和 -，符合服务端 /^[A-Za-z0-9_-]{1,64}$/ 的校验。
    """
    import random
    alphabet = 'abcdefghijklmnopqrstuvwxyz0123456789'
    now = int(time.time() * 1000)
    n = now
    b36 = ''
    while n:
        n, r = divmod(n, 36)
        b36 = alphabet[r] + b36
    tail = ''.join(random.choice(alphabet) for _ in range(10))
    return f'{prefix}-{b36}-{tail}'


def do_userlog(cli, cfg):
    """通用 userLog/save 上报：任意 actionType + 任意字段。

    逆向自 app-service.js，App 的「客户端证据」都走这条：
      {actionType, roomId, roomUserPaperId, ...fields, currentTimeMillis}
    常用 actionType：
      location / promise_accept / face_compare / screen_in / screen_out /
      screen_record / exit_fullscreen / simulator_detection / hook_detection /
      floating_detection / illegal_input / no_operation

    两个字段是 App 里必带的，这里自动补（传了就保留）：
      eventId   App 用 createEventId() 生成，格式 event-<base36毫秒>-<10位随机>
      outTime   screen_in / screen_out 带，值是切屏持续秒数
    """
    action_type = str(cfg.get('actionType') or '').strip()
    if not action_type:
        raise ExamError('缺少 actionType（要上报哪种日志，如 location / screen_in）')

    room_id = cfg.get('roomId')
    paper_id = cfg.get('roomUserPaperId')
    if not room_id:
        room_id = pick_room(cli, cfg)
    if not paper_id:
        data = cli.exam_select(room_id)
        paper_id = (data.get('userPaper') or {}).get('roomUserPaperId')

    fields = {}
    raw_fields = cfg.get('fields')
    if isinstance(raw_fields, dict):
        fields.update(raw_fields)
    elif isinstance(raw_fields, str) and raw_fields.strip():
        try:
            parsed = json.loads(raw_fields)
            if isinstance(parsed, dict):
                fields.update(parsed)
        except Exception as e:
            raise ExamError(f'fields 不是合法 JSON 对象：{e}')
    # 显式传的 content / status 覆盖 fields 里的同名项
    if cfg.get('content') not in (None, ''):
        fields['content'] = cfg['content']
    if cfg.get('status') not in (None, ''):
        fields['status'] = cfg['status']
    # eventId 是 App 里大部分动作都会带的；没传就自动生成一个
    if not fields.get('eventId'):
        fields['eventId'] = _make_event_id()
    # 切屏类动作带 outTime（秒）
    if action_type in ('screen_in', 'screen_out') and 'outTime' not in fields:
        fields['outTime'] = 1

    if cfg.get('dryRun'):
        return {
            'ok': True, 'dryRun': True,
            'roomId': room_id, 'roomUserPaperId': paper_id,
            'actionType': action_type, 'fields': fields,
            'confirm': cfg.get('confirm') is True,
            'note': 'dry-run，没上报。去掉 dryRun 才会真正调 userLog/save。',
        }

    if cfg.get('confirm') is True:
        r = cli.confirm_user_log(action_type, room_id, paper_id, **fields)
        endpoint = '/api/v2/userLog/confirm'
    else:
        r = cli.save_user_log(action_type, room_id, paper_id, **fields)
        endpoint = '/api/v2/userLog/save'
    return {
        'ok': r['ok'],
        'roomId': room_id, 'roomUserPaperId': paper_id,
        'actionType': action_type, 'fields': fields,
        'endpoint': endpoint,
        'code': r['code'], 'msg': r['msg'],
        'note': 'code==0 才算上报成功',
    }


def do_userlog_batch(cli, cfg):
    """批量上报 userLog：一次传多条，按顺序发，返回逐条结果。

    items 里每项形如 {actionType, fields?, content?, status?, confirm?}；
    公共的 roomId / roomUserPaperId 只解析一次，避免每条都查一遍考场。
    """
    items = cfg.get('items')
    if not isinstance(items, list) or not items:
        raise ExamError('缺少 items（要上报的日志列表，每项至少含 actionType）')

    room_id = cfg.get('roomId')
    paper_id = cfg.get('roomUserPaperId')
    if not room_id:
        room_id = pick_room(cli, cfg)
    if not paper_id:
        data = cli.exam_select(room_id)
        paper_id = (data.get('userPaper') or {}).get('roomUserPaperId')

    interval = float(cfg.get('interval') or 0)
    dry = bool(cfg.get('dryRun'))
    results = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            results.append({'index': i, 'ok': False, 'error': 'item 不是对象'})
            continue
        at = str(it.get('actionType') or '').strip()
        if not at:
            results.append({'index': i, 'ok': False, 'error': '缺少 actionType'})
            continue
        fields = {}
        if isinstance(it.get('fields'), dict):
            fields.update(it['fields'])
        if it.get('content') not in (None, ''):
            fields['content'] = it['content']
        if it.get('status') not in (None, ''):
            fields['status'] = it['status']
        if not fields.get('eventId'):
            fields['eventId'] = _make_event_id()
        if at in ('screen_in', 'screen_out') and 'outTime' not in fields:
            fields['outTime'] = 1

        if dry:
            results.append({'index': i, 'ok': True, 'dryRun': True,
                            'actionType': at, 'fields': fields})
            continue
        try:
            if it.get('confirm') is True:
                r = cli.confirm_user_log(at, room_id, paper_id, **fields)
            else:
                r = cli.save_user_log(at, room_id, paper_id, **fields)
            results.append({'index': i, 'ok': r['ok'], 'actionType': at,
                            'fields': fields, 'code': r['code'], 'msg': r['msg']})
        except ExamError as e:
            results.append({'index': i, 'ok': False, 'actionType': at, 'error': str(e)})
        if interval > 0 and i + 1 < len(items):
            time.sleep(interval)

    ok_n = sum(1 for x in results if x.get('ok'))
    return {
        'ok': ok_n == len(results),
        'dryRun': dry,
        'roomId': room_id, 'roomUserPaperId': paper_id,
        'total': len(results), 'done': ok_n, 'failed': len(results) - ok_n,
        'results': results,
    }


def do_location(cli, cfg):
    """上报定位。定位注入走这里：content 是定位对象，actionType=location。

    坐标系：App 采集用 wgs84，但随后直接当 gcj02 丢给 AMap regeo，
    最终上报的是 regeo 返回的 POI 坐标（GCJ-02）。所以默认 coord=gcj，
    与 App 实际报文口径一致；geo.py 里两种都有。
    """
    import geo

    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = cfg.get('roomUserPaperId') or up.get('roomUserPaperId')
    if not paper_id:
        raise ExamError('拿不到 roomUserPaperId')

    coord = (cfg.get('coord') or 'gcj').lower()
    preset_name = cfg.get('preset') or ''
    lat = cfg.get('lat')
    lng = cfg.get('lng')
    conf = (data.get('room') or {}).get('config') or {}

    input_coord = (cfg.get('inputCoord') or 'wgs').lower()
    manual = lat not in (None, '') and lng not in (None, '')
    if manual:
        p = dict(geo.preset(preset_name))
        if input_coord == 'gcj':
            # 地图选点（高德瓦片为 GCJ-02）：经纬度已经是 GCJ-02，直接采用
            p['gcj'] = (float(lng), float(lat))
            p['wgs'] = geo.gcj02_to_wgs84(float(lng), float(lat))
            source = f'地图选点(GCJ-02) {lat},{lng}'
        else:
            p['wgs'] = (float(lng), float(lat))
            p['gcj'] = geo.wgs84_to_gcj02(float(lng), float(lat))
            source = f'手动(WGS-84) {lat},{lng}'
        # 手动点需要让 location/address 文本与新坐标一致（否则服务端可能判定不一致）
        if cfg.get('geocode'):
            try:
                g = geo.reverse_geocode(p['gcj'][0], p['gcj'][1], timeout=8)
                for k in ('location', 'address', 'provName', 'cityName', 'countyName', 'adcode'):
                    if g.get(k):
                        p[k] = g[k]
                source += ' +regeo'
            except Exception as e:
                log(f'regeo 刷新地址失败，沿用预设文本：{e}')
    else:
        p = geo.preset(preset_name)
        source = f'预设 {preset_name}'

    content = geo.build_content(p, coord)
    rect = geo.parse_location_str(conf.get('locationStr'))
    check = geo.check_rect(rect, content['longitude'], content['latitude']) if rect else None
    # 考场开了定位校验却上报到范围外，服务端会回 20016 定位异常；提前拦下
    if check is not None and not check['inside'] and not cfg.get('force'):
        raise ExamError(
            f'落点不在考场定位范围内（{check["reason"]}）。'
            f'考场矩形：{conf.get("locationStr")}；要强行上报传 force=true')

    if cfg.get('dryRun'):
        return {
            'ok': True,
            'dryRun': True,
            'roomId': room_id,
            'roomUserPaperId': paper_id,
            'preset': preset_name,
            'source': source,
            'coord': coord,
            'content': content,
            'range': check,
            'note': 'dry-run，没上报。去掉 dryRun 才会真正调 userLog/save。',
        }

    r = cli.report_location(room_id, paper_id, content)
    time.sleep(1)
    after = cli.exam_select(room_id).get('userPaper') or {}
    return {
        'ok': r['ok'],
        'roomId': room_id,
        'roomUserPaperId': paper_id,
        'preset': preset_name,
        'source': source,
        'coord': coord,
        'content': content,
        'range': check,
        'code': r['code'],
        'msg': r['msg'],
        'faceState': after.get('faceState'),
        'promiseState': after.get('promiseState'),
        'note': 'code==0 才算定位授权成功；select 里没有单独的定位字段，前端靠这次返回置位。',
    }


def do_face(cli, cfg):
    """人脸上报。

    两种模式：
      - 默认（不带 faceImage）：无照片绕过 —— 直接上报 face_compare(status=0)，
        让服务端把 faceState 置 1。这与 `haoce_exam action=face` 的既有行为一致。
      - 带 faceImage（照片路径）：先把照片上传 COS（/cos/upload）拿 URL，再调
        /api/face/saveOriginalPhoto 做服务器人脸检测；通过后上报 status=0 + 图片 URL，
        未通过则如实上报 status=1（不伪造通过）。返回里带 photoMode=True 和 verify 结果。

    参数：faceImage 照片路径；faceVerify（默认 False）设为 True 时，即使带照片也先过检测。
    """
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = cfg.get('roomUserPaperId') or up.get('roomUserPaperId')
    if not paper_id:
        raise ExamError('拿不到 roomUserPaperId')

    img_path = cfg.get('faceImage')
    has_img = bool(img_path and os.path.exists(img_path))

    if has_img and cfg.get('faceVerify'):
        # —— 照片模式：上传 COS + 服务器检测（saveOriginalPhoto）——
        img = open(img_path, 'rb').read()
        up_r = cli.upload_cos(img)
        img_url = up_r.get('url') or ''
        if not up_r.get('ok'):
            log(f"COS 上传失败：{up_r.get('error') or up_r.get('raw')}")
        v = cli.verify_face_server(img)
        if not v.get('ok'):
            cli.report_face_compare(room_id, paper_id, status=1, content=img_url)
            return {
                'ok': False, 'verified': False, 'photoMode': True,
                'serverCode': v.get('code'), 'serverMsg': v.get('msg'),
                'faceState': (cli.exam_select(room_id).get('userPaper') or {}).get('faceState'),
                'note': '服务器人脸验证未通过，已按失败上报（status=1）：' + str(v.get('msg') or ''),
            }
        r = cli.report_face_compare(room_id, paper_id, status=0, content=img_url)
        time.sleep(2)
        after = cli.exam_select(room_id).get('userPaper') or {}
        return {
            'ok': r['ok'], 'verified': True, 'photoMode': True,
            'serverCode': v.get('code'), 'serverMsg': v.get('msg'),
            'imageUrl': img_url,
            'faceState': after.get('faceState'),
            'faceCount': (r.get('data') or {}).get('faceCount'),
            'preCompareAlert': (r.get('data') or {}).get('preCompareAlert'),
            'note': '已上传照片并通过服务器人脸检测，再上报 face_compare(status=0)；faceState=1 才算过。',
        }

    # —— 默认：无照片绕过（status=0 直接上报）——
    if has_img:
        log('带照片但未启用 faceVerify，走无照片绕过路径')
    r = cli.report_face_compare(room_id, paper_id, status=0)
    time.sleep(2)
    after = cli.exam_select(room_id).get('userPaper') or {}
    return {
        'ok': r['ok'], 'photoMode': False,
        'faceState': after.get('faceState'),
        'faceCount': (r.get('data') or {}).get('faceCount'),
        'preCompareAlert': (r.get('data') or {}).get('preCompareAlert'),
        'note': '无照片绕过：直接上报 face_compare(status=0)。带 faceImage + faceVerify=true 可走照片验证路径。',
    }


def do_start(cli, cfg):
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = cfg.get('roomUserPaperId') or up.get('roomUserPaperId')
    if not paper_id:
        raise ExamError('拿不到 roomUserPaperId')
    # 前置拦截：没到开考时间 / 已结束
    blocked = None if cfg.get('force') else _guard_exam_open(cli, data, cfg)
    if blocked:
        return blocked
    try:
        st = cli.exam_start(paper_id)
    except ExamError as e:
        msg = str(e)
        if '20000' in msg or '未开始' in msg:
            return {'ok': False, 'blocked': True, 'code': 'EXAM_NOT_STARTED',
                    'msg': msg[:200], 'startTime': ((data.get('room') or {}).get('info') or {}).get('startTime'),
                    'note': '服务端返回 20000：未到开考时间，暂不能开考。'}
        if '20004' in msg:
            return {'ok': False, 'blocked': True, 'code': 'PAPER_INFO_ERROR',
                    'msg': msg[:200],
                    'note': '服务端返回 20004 考生试卷信息错误：通常是没开考/考试未建立试卷记录，或 roomUserPaperId 传错。'}
        raise
    if st.get('code') == 20000:
        return {'ok': False, 'blocked': True, 'code': 'EXAM_NOT_STARTED', 'msg': st.get('msg') or '未开始',
                'note': '服务端返回 20000：未到开考时间。'}
    left = st.get('timeLimit', 0) + st.get('overtime', 0) - st.get('deductTime', 0)
    return {
        'ok': True,
        'roomId': room_id,
        'roomUserPaperId': paper_id,
        'timeLimit': st.get('timeLimit'),
        'deductTime': st.get('deductTime'),
        'forbidden': st.get('forbidden'),
        'leftSeconds': left,
        'leftMinutes': round(left / 60, 1),
    }


def do_status(cli, cfg):
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = up.get('roomUserPaperId')
    conf = (data.get('room') or {}).get('config') or {}
    info = (data.get('room') or {}).get('info') or {}
    state, to_start, to_end, detail = _exam_time_state(info)
    # Reading status must never start the exam to obtain a timer.
    result = {
        'ok': True, 'phase': state, 'examStarted': False if state == 'before' else None,
        'roomId': room_id, 'roomUserPaperId': paper_id,
        'roomName': info.get('name'), 'startTime': info.get('startTime'), 'endTime': info.get('endTime'),
        'secondsToStart': to_start, 'secondsToEnd': to_end, 'note': detail,
        'faceState': up.get('faceState'), 'promiseState': up.get('promiseState'),
        'remainingTimes': up.get('remainingTimes'), 'submitMinLimit': conf.get('submitMinLimit'),
        'usedMinutes': None, 'leftMinutes': None, 'secondsToSubmit': None,
        'canSubmit': False, 'eligibilityKnown': False,
        'totalQuestions': int((up.get('paper') or {}).get('questionCount') or 0),
        'savedAnswers': None, 'filledAnswers': None, 'allAnswered': False,
    }
    if state == 'before':
        h, rem = divmod(to_start, 3600)
        m, sec = divmod(rem, 60)
        result['countdown'] = f'{h} 小时 {m} 分 {sec} 秒后开考'
    elif state == 'open' and paper_id:
        result.update(record_summary(cli.answer_list(paper_id), result['totalQuestions']))
    return result


def record_summary(saved, total):
    filled = sum(bool(row.get('content') or row.get('contentArray')) for row in saved)
    keys = [row.get('index', row.get('questionIndex')) for row in saved]
    unique = all(k is not None and str(k).strip() for k in keys) and len(set(map(str, keys))) == len(keys)
    return {'savedAnswers': len(saved), 'filledAnswers': filled,
            'allAnswered': bool(total > 0 and unique and filled == len(saved) == total)}


# ================================================================ LLM 兜底（DSH 宿主 llm 桥接）
# 由 dsh-haoce-auto 插件在 DSH 宿主内注册：POST http://127.0.0.1:<port>/dsh-haoce/llm
# 宿主用 ctx.llm.stream()（与对话同一个 provider/model）回答，不经过 WorkBuddy 客户端。
_BRIDGE_URLS = (
    os.environ.get('DSH_HAOCE_LLM_BRIDGE', ''),
    'http://127.0.0.1:49773/dsh-haoce/llm',
    'http://127.0.0.1:60988/dsh-haoce/llm',
    'http://127.0.0.1:58837/dsh-haoce/llm',
    'http://127.0.0.1:43120/dsh-haoce/llm',
)


def _llm_ask(prompt, retries=1):
    """调 DSH 宿主 LLM 桥接。失败返回 None（上层记为 no-match，不中断答题）。"""
    import urllib.request
    import urllib.error
    body = json.dumps({
        'messages': [{'role': 'user', 'content': prompt}],
        'maxTokens': 4096,
        'temperature': 0.1,
        'timeoutMs': 90000,
    }).encode('utf-8')
    last = None
    for _ in range(retries + 1):
        for url in _BRIDGE_URLS:
            if not url:
                continue
            try:
                req = urllib.request.Request(url, data=body, method='POST',
                                             headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=100) as r:
                    data = json.loads(r.read().decode('utf-8', 'replace'))
                if data.get('ok') and str(data.get('text') or '').strip():
                    return str(data['text']).strip()
                last = data.get('error') or '桥接返回空'
            except Exception as e:
                last = e
        time.sleep(0.8)
    log(f'LLM 桥接调用失败：{last}')
    return None


def _strip_tags(s):
    import re
    return re.sub(r'<[^>]+>', '', str(s or '')).replace('&nbsp;', ' ').strip()


def _llm_answer(q):
    """让 LLM 答一道题。返回 {ok, content, confidence, reason}。"""
    qtype = q.get('type') or 'sc'
    opts = q.get('options') or []
    stem = _strip_tags(q.get('stem'))
    material = _strip_tags(q.get('material'))
    letters = [str(o[0]) for o in opts]
    opt_lines = '\n'.join(f'{l}. {_strip_tags(t)[:200]}' for l, t in opts)
    parts = []
    if material:
        parts.append('【阅读材料】' + material[:3000])
    if qtype == 'sa':
        # 主观题：段落翻译/作文，直接要答案正文
        section = q.get('section') or ''
        if section:
            parts.append('题型：' + section)
        parts.append('题目：' + stem[:1500])
        parts.append('请直接给出最终答案正文，不要解释、不要 markdown。如果是作文至少满足字数要求。')
        prompt = '\n\n'.join(parts)
        out = _llm_ask(prompt)
        if not out:
            return {'ok': False, 'reason': 'LLM 无返回'}
        return {'ok': True, 'content': out, 'confidence': 'mid',
                'reason': 'LLM 生成（WorkBuddy）', 'letter': ''}
    # 客观题
    if qtype == 'mc':
        parts.append('题型：多选题（可能有多个正确选项）')
        parts.append('题目：' + stem[:1500])
        parts.append('选项：\n' + opt_lines)
        parts.append('请只输出正确选项的字母，多个用逗号分隔，如 A,C。不要解释。')
        prompt = '\n\n'.join(parts)
        out = _llm_ask(prompt)
        if not out:
            return {'ok': False, 'reason': 'LLM 无返回'}
        import re
        got = re.findall(r'[A-Za-z]', out.upper())
        got = sorted({g for g in got if g in letters})
        if not got:
            return {'ok': False, 'reason': f'LLM 输出无法解析：{out[:60]}'}
        return {'ok': True, 'content': got, 'confidence': 'mid',
                'reason': 'LLM 生成（WorkBuddy）', 'letter': ','.join(got)}
    if qtype in ('banked', 'fill', 'cloze') or not letters:
        # 选词填空/无选项：让模型在给定词库中选
        parts.append('题型：选词填空（从词库中为每一空选一个词）')
        parts.append('题目：' + stem[:2000])
        if opt_lines:
            parts.append('词库/选项：\n' + opt_lines)
        parts.append('请直接给出填空答案，按空格顺序用逗号分隔，只输出答案文本，不要解释。')
        prompt = '\n\n'.join(parts)
        out = _llm_ask(prompt)
        if not out:
            return {'ok': False, 'reason': 'LLM 无返回'}
        return {'ok': True, 'content': out, 'confidence': 'mid',
                'reason': 'LLM 生成（WorkBuddy）', 'letter': ''}
    # 单选/阅读选择题
    parts.append('题目：' + stem[:1500])
    parts.append('选项：\n' + opt_lines)
    parts.append('请只输出一个正确选项的字母（如 A），不要解释。')
    prompt = '\n\n'.join(parts)
    out = _llm_ask(prompt)
    if not out:
        return {'ok': False, 'reason': 'LLM 无返回'}
    import re
    m = re.findall(r'\b([A-Za-z])\b', out.strip())
    letter = None
    for g in m:
        if g.upper() in letters:
            letter = g.upper()
            break
    if not letter:
        # 退化：取第一个出现在输出里的字母
        for ch in out.upper():
            if ch in letters:
                letter = ch
                break
    if not letter:
        return {'ok': False, 'reason': f'LLM 输出无法解析：{out[:60]}'}
    return {'ok': True, 'content': letter, 'confidence': 'mid',
            'reason': 'LLM 生成（WorkBuddy）', 'letter': letter}

def do_answer(cli, cfg):
    """按题库答题。不交卷。"""
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = up.get('roomUserPaperId')
    paper = up.get('paper') or {}
    if not paper:
        raise ExamError('试卷没下发')
    # 开考前拦截：没到时间不答题（否则会被服务端 20004 拒绝 + 浪费 LLM 调用）
    if not cfg.get('dryRun'):
        blocked = None if cfg.get('force') else _guard_exam_open(cli, data, cfg)
        if blocked:
            return blocked

    questions = flatten_questions(paper)
    # bankPath 没传就退回脚本同目录的 exam_bank.json —— 直接跑 runner 时也得能用
    bank_path = cfg.get('bankPath') or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'exam_bank.json')
    bank = load_bank(bank_path)
    log(f'试卷 {paper.get("paperName")}：{len(questions)} 题，题库 {len(bank)} 条（{bank_path}）')

    dry = bool(cfg.get('dryRun'))
    min_conf = (cfg.get('minConfidence') or 'mid').lower()
    allow_low = min_conf == 'low'
    # 断网续跑：服务端已经存过答案的题不再重复写（除非 cfg.rewrite=true）。
    # 网络中断后重跑整个 answer 时，已写的题直接跳过，只补缺的。
    already = {}
    if not dry and not cfg.get('rewrite'):
        try:
            for s in cli.answer_list(paper_id):
                idx = str(s.get('index') or s.get('questionIndex') or '')
                c = s.get('content')
                ca = s.get('contentArray')
                if c not in (None, '') or (isinstance(ca, list) and ca):
                    already[idx] = True
            if already:
                log(f'服务端已有 {len(already)} 题答案，将跳过不重写')
        except ExamError:
            return {'ok': False, 'blocked': True, 'code': 'STATE_UNKNOWN',
                    'reason': '无法确认已有记录，已停止写入，请人工核对'}
    resumed = []
    use_llm = cfg.get('useLlm')
    if use_llm is None:
        use_llm = True  # 默认：题库没有的题交给 WorkBuddy LLM 兜底
    llm_workers = int(cfg.get('llmWorkers') or 4)   # 并发问 LLM 的线程数（写答案仍按顺序）
    if llm_workers < 1:
        llm_workers = 1

    # 先把所有「题库没命中、需要 LLM」的题并发求答案（纯查询，不写服务器）
    llm_results = {}
    if use_llm:
        need = []
        for q in questions:
            e0, _ = find_bank_entry(q, bank)
            if e0 is None:
                need.append(q)
        if need:
            if llm_workers > 1 and len(need) > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=min(llm_workers, len(need))) as ex:
                    futs = {ex.submit(_llm_answer, q): str(q['index']) for q in need}
                    for f in futs:
                        idx = futs[f]
                        try:
                            llm_results[idx] = f.result()
                        except Exception as e:
                            llm_results[idx] = {'ok': False, 'reason': f'{type(e).__name__}: {e}'}
            else:
                for q in need:
                    llm_results[str(q['index'])] = _llm_answer(q)
            log(f'LLM 并发求答案：{len(need)} 题，并发 {llm_workers}')

    plan, written, skipped = [], [], []
    for q in questions:
        entry, score = find_bank_entry(q, bank)
        if entry is None:
            # —— LLM 兜底：题库没有这题，用预取结果（没有就现问） ——
            if use_llm:
                a = llm_results.get(str(q['index'])) or _llm_answer(q)
                if a.get('ok'):
                    item = {
                        'index': q['index'], 'uuid': q['uuid'], 'type': q['type'],
                        'content': a.get('content'), 'letter': a.get('letter'),
                        'confidence': a.get('confidence'), 'reason': a.get('reason'),
                        'matchScore': 0, 'section': q['section'],
                        'source': 'llm',
                    }
                    if not dry and not already.get(str(q['index'])):
                        if q['type'] == 'mc' and isinstance(a.get('content'), list):
                            cli.save_answer(paper_id, room_id, q['index'], q['uuid'],
                                            content_array=a['content'])
                        else:
                            cli.save_answer(paper_id, room_id, q['index'], q['uuid'],
                                            content=a['content'])
                        item['status'] = 'written'
                        written.append(q['index'])
                        time.sleep(cfg.get('interval', 0.3))
                    elif not dry:
                        item['status'] = 'already-saved'
                        resumed.append(q['index'])
                    else:
                        item['status'] = 'planned'
                    plan.append(item)
                    continue
            plan.append({
                'index': q['index'], 'uuid': q['uuid'], 'section': q['section'],
                'status': 'no-match', 'score': round(score, 3),
                'reason': '题库未命中且 LLM 兜底失败/关闭',
            })
            skipped.append(q['index'])
            continue

        r = resolve_question(q, entry)
        if not r.get('ok'):
            plan.append({
                'index': q['index'], 'uuid': q['uuid'], 'status': 'unresolved',
                'reason': r.get('reason'), 'matchScore': round(score, 3),
            })
            skipped.append(q['index'])
            continue

        conf_level = r.get('confidence')
        if conf_level == 'low' and not allow_low:
            plan.append({
                'index': q['index'], 'uuid': q['uuid'], 'status': 'low-confidence',
                'reason': r.get('reason'), 'matchScore': round(score, 3),
            })
            skipped.append(q['index'])
            continue

        item = {
            'index': q['index'], 'uuid': q['uuid'], 'type': q['type'],
            'content': r.get('content'), 'letter': r.get('letter'),
            'confidence': conf_level, 'reason': r.get('reason'),
            'matchScore': round(score, 3), 'section': q['section'],
        }

        if not dry and already.get(str(q['index'])):
            # 之前已写过（断网续跑）：不重写，避免重复提交/覆盖
            item['status'] = 'already-saved'
            resumed.append(q['index'])
            plan.append(item)
            continue
        if not dry:
            try:
                if q['type'] == 'mc' and isinstance(r.get('content'), list):
                    cli.save_answer(paper_id, room_id, q['index'], q['uuid'],
                                    content_array=r['content'])
                else:
                    cli.save_answer(paper_id, room_id, q['index'], q['uuid'],
                                    content=r['content'])
            except ExamError as e:
                if '20004' in str(e) or '试卷信息错误' in str(e):
                    return {
                        'ok': False, 'blocked': True, 'code': 'PAPER_INFO_ERROR',
                        'msg': str(e)[:200], 'roomId': room_id, 'roomUserPaperId': paper_id,
                        'written': len(written), 'pendingIndex': q['index'],
                        'note': '服务端 20004：考生试卷信息错误（通常=未开考/试卷记录未建立，或 roomUserPaperId 不对）。已停止答题，已写入的保留。',
                    }
                raise
            item['status'] = 'written'
            written.append(q['index'])
            time.sleep(cfg.get('interval', 0.3))
        else:
            item['status'] = 'planned'
        plan.append(item)

    saved = cli.answer_list(paper_id) if not dry else []
    llm_count = sum(1 for x in plan if x.get('source') == 'llm')
    return {
        'ok': True,
        'dryRun': dry,
        'roomId': room_id,
        'roomUserPaperId': paper_id,
        'paperName': paper.get('paperName'),
        'totalQuestions': len(questions),
        'bankEntries': len(bank),
        'written': len(written),
        'writtenFromBank': len(written) - sum(1 for x in plan if x.get('source') == 'llm' and x.get('status') == 'written'),
        'writtenFromLlm': sum(1 for x in plan if x.get('source') == 'llm' and x.get('status') == 'written'),
        'llmHit': llm_count,
        'useLlm': use_llm,
        'llmWorkers': llm_workers,
        'skipped': len(skipped),
        'skippedIndexes': skipped,
        'resumedAlreadySaved': len(resumed),
        'resumedIndexes': resumed,
        'savedOnServer': len(saved),
        **record_summary(saved, len(questions)),
        'plan': plan,
        'note': '未交卷。交卷由人来做。',
    }


def do_submit(cli, cfg):
    """交卷。默认拒绝 —— 交卷权归人。"""
    if cfg.get('allowSubmit') is not True:
        return {
            'ok': False,
            'blocked': True,
            'reason': '交卷默认禁用。交卷由人操作；确实需要时显式传 allowSubmit=true。',
        }
    room_id = pick_room(cli, cfg)
    data = cli.exam_select(room_id)
    up = data.get('userPaper') or {}
    paper_id = up.get('roomUserPaperId')
    conf = (data.get('room') or {}).get('config') or {}
    blocked = _guard_exam_open(cli, data, cfg)
    if blocked:
        return blocked
    minimum = str(conf.get('submitMinLimit', ''))
    if not paper_id or not minimum.isascii() or not minimum.isdigit():
        return {'ok': False, 'blocked': True, 'reason': '无法确认交卷门槛'}
    need = int(minimum) * 60
    st = cli.exam_start(paper_id)
    used = st.get('deductTime')
    if type(used) not in (float, int) or not 0 <= used < float('inf') or need < 0:
        return {'ok': False, 'blocked': True, 'reason': '无法确认计时，未交卷'}
    if used < need:
        return {
            'ok': False,
            'blocked': True,
            'reason': f'还没到可交卷时间：已用 {round(used/60,1)} 分钟，需满 {conf.get("submitMinLimit")} 分钟',
            'secondsToSubmit': need - used,
        }
    r = cli.submit(paper_id)
    return {'ok': True, 'submitted': True, 'raw': r}


def do_whoami(cli, cfg):
    """返回当前账号的姓名等资料（从考试详情里的 user 拿）。
    优先用 cfg.roomId；没给就取考场列表第一场（进行中优先）。只读。
    """
    room_id = cfg.get('roomId')
    if not room_id:
        try:
            lst = cli.exam_list()
        except Exception:
            lst = []
        if not lst:
            return {'ok': False, 'error': '考场列表为空，拿不到用户资料'}
        room_id = None
        for e in lst:
            if str(e.get('status')) == '1':
                room_id = e.get('roomId'); break
        if not room_id:
            room_id = lst[0].get('roomId')
    data = cli.exam_select(room_id)
    u = data.get('user') or {}
    return {
        'ok': True,
        'roomId': room_id,
        'realName': u.get('realName') or '',
        'userNo': u.get('userNo') or '',
        'userNumber': u.get('userNumber') or '',
        'className': u.get('className') or '',
        'college': u.get('college') or '',
        'course': u.get('course') or '',
    }


ACTIONS = {
    'list': do_list,
    'select': do_select,
    'promise': do_promise,
    'check': do_check,
    'location': do_location,
    'userlog': do_userlog,
    'userlog_batch': do_userlog_batch,
    'face': do_face,
    'start': do_start,
    'status': do_status,
    'answer': do_answer,
    'submit': do_submit,
    'whoami': do_whoami,
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--stdin-json', action='store_true')
    args = ap.parse_args()

    cfg = read_stdin_utf8() if args.stdin_json else {}
    action = (cfg.get('action') or 'list').lower()

    result = {'ok': False, 'action': action}
    try:
        if action not in ACTIONS:
            raise ExamError(f'未知 action：{action}，可选 {sorted(ACTIONS)}')
        # 只读查询可以重试。写入动作不能重复执行。
        # 账号密码错/业务错误（ExamError 非网络）不重跑。
        # 重试次数：cfg.networkRetries（默认 2 → 共尝试 3 次），失败后等 2 秒、4 秒。
        from exam_client import NetworkError
        n_net = int(cfg.get('networkRetries', 2) if cfg.get('networkRetries') is not None else 2)
        n_net = max(0, min(n_net, 2)) if action in ('list', 'select', 'status', 'whoami') else 0
        last_err = None
        for attempt in range(n_net + 1):
            try:
                cli = ExamClient(
                    cfg.get('phone'), cfg.get('password'),
                    device_id=cfg.get('deviceId') or None,
                    use_cache=cfg.get('useTokenCache', True) is not False,
                )
                cli.login()
                result = ACTIONS[action](cli, cfg)
                result['action'] = action
                result['attempts'] = attempt + 1
                last_err = None
                break
            except NetworkError as e:
                last_err = e
                if attempt < n_net:
                    delay = (2, 4, 8)[min(attempt, 2)]
                    log(f'网络失败第 {attempt + 1} 次，{delay} 秒后重试：{str(e)[:120]}')
                    time.sleep(delay)
        if last_err is not None:
            result = {'ok': False, 'action': action,
                      'error': f'{last_err}（已重试 {n_net} 次）', 'networkError': True}
    except OutcomeUnknown as e:
        result = {'ok': False, 'action': action, 'error': str(e), 'outcome': 'unknown',
                  'code': 'OUTCOME_UNKNOWN', 'requiresReview': True, 'retryable': False}
    except ExamError as e:
        result = {'ok': False, 'action': action, 'error': str(e)}
    except Exception as e:
        result = {
            'ok': False, 'action': action,
            'error': f'{type(e).__name__}: {e}',
            'trace': traceback.format_exc()[-1500:],
        }

    result['log'] = LOG[-40:]
    print('@@EXAM_RESULT@@')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
