# -*- coding: utf-8 -*-
"""好策定位注入 · 网络层改写（mitmproxy addon）。

拦两处，互相印证：
  1) 请求 adm.haoce.com/api/v2/userLog/save
       body = {"text": AES-CBC(json)}
       若 json.actionType == "location"：
         content 是字符串化的定位对象 → 解开改 latitude/longitude/location/address…
         再按原 key/iv 加密回去，并刷新 currentTimeMillis
  2) 响应 restapi.amap.com/v3/geocode/regeo
       直接把 regeocode 换成目标落点的地址/POI，避免 App 本地拼出的地址和坐标对不上

用法：
  set HAOCE_LOC_PRESET=示例点        （或 HAOCE_LOC_LAT / HAOCE_LOC_LNG 手填）
  mitmdump -p 8080 -s python/location_rewrite.py
  手机 Wi-Fi 代理指向 <本机IP>:8080，装 mitmproxy 证书

依赖：mitmproxy（addon 运行环境）、cryptography（解密已在 exam_client 里用）。
不装 mitmproxy 也能跑 --selftest，验证解密→改写→加密链路。
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import geo  # noqa: E402

try:  # 在 mitmproxy 里运行才有；单独 selftest 不需要
    from mitmproxy import http  # noqa: E402
except Exception:  # pragma: no cover
    http = None

from exam_client import decrypt, encrypt  # noqa: E402

TARGET_PATH = '/api/v2/userLog/save'
REGEO_HOST = 'restapi.amap.com'
REGEO_PATH = '/v3/geocode/regeo'


def load_target():
    """从环境变量取落点：预设名优先，其次手填经纬度。"""
    name = os.environ.get('HAOCE_LOC_PRESET', '示例点')
    p = dict(geo.preset(name))
    if os.environ.get('HAOCE_LOC_LAT') and os.environ.get('HAOCE_LOC_LNG'):
        lat = float(os.environ['HAOCE_LOC_LAT'])
        lng = float(os.environ['HAOCE_LOC_LNG'])
        p['wgs'] = (lng, lat)
        p['gcj'] = geo.wgs84_to_gcj02(lng, lat)
    return p


TARGET = load_target()


def rewrite_content(obj):
    """把 actionType=location 的 content 改成目标点。原地改，返回是否改过。"""
    if obj.get('actionType') != 'location':
        return False
    content = obj.get('content')
    if isinstance(content, str):
        try:
            inner = json.loads(content)
        except Exception:
            inner = {}
    elif isinstance(content, dict):
        inner = dict(content)
    else:
        inner = {}

    inner.update(geo.build_content(TARGET, 'gcj'))
    # app 侧还有一层 location/address 文本，来自 AMap 逆地理；一并换掉
    obj['content'] = json.dumps(inner, ensure_ascii=False)
    return True


def rewrite_save_body(text):
    """把 {"text": 密文} 解开 → 改写 → 重新加密。返回新 body 字符串或 None。"""
    try:
        outer = json.loads(text)
    except Exception:
        return None
    blob = outer.get('text')
    if not isinstance(blob, str):
        return None
    obj = decrypt(blob)
    if not isinstance(obj, dict):
        return None
    if not rewrite_content(obj):
        return None
    return json.dumps(encrypt(obj), ensure_ascii=False)


class HaoceLocationAddon:
    def request(self, flow):
        if flow.request.host not in ('adm.haoce.com', 'exam.haoce.com'):
            return
        if TARGET_PATH not in flow.request.path:
            return
        if flow.request.method.upper() != 'POST':
            return
        raw = flow.request.get_text(strict=False)
        new = rewrite_save_body(raw)
        if new:
            flow.request.set_text(new)
            print(f'[haoce-loc] rewrote {flow.request.path} -> {TARGET["gcj"]}', flush=True)

    def response(self, flow):
        if flow.request.host != REGEO_HOST or REGEO_PATH not in flow.request.path:
            return
        try:
            flow.response.set_text(json.dumps(geo.regeo_payload(TARGET), ensure_ascii=False))
            print('[haoce-loc] rewrote regeo response', flush=True)
        except Exception as e:  # noqa: BLE001
            print('[haoce-loc] regeo rewrite failed:', e, flush=True)


addons = [HaoceLocationAddon()]


# ---------------------------------------------------------------- 自检
def _selftest():
    body = {
        'actionType': 'location',
        'roomId': 1,
        'roomUserPaperId': 2,
        'content': json.dumps({'latitude': 1.0, 'longitude': 2.0, 'address': 'x'}, ensure_ascii=False),
    }
    enc = encrypt(body)
    wire = json.dumps(enc, ensure_ascii=False)
    out = rewrite_save_body(wire)
    assert out, 'rewrite 失败'
    back = decrypt(json.loads(out)['text'])
    inner = json.loads(back['content'])
    assert abs(inner['latitude'] - TARGET['gcj'][1]) < 1e-9, inner
    assert abs(inner['longitude'] - TARGET['gcj'][0]) < 1e-9, inner
    assert back['actionType'] == 'location'
    assert 'currentTimeMillis' in back
    print('[selftest] OK', json.dumps(inner, ensure_ascii=False))
    # 非 location 的不应被改
    other = encrypt({'actionType': 'promise_accept', 'content': '{}'})
    assert rewrite_save_body(json.dumps(other, ensure_ascii=False)) is None
    print('[selftest] non-location untouched OK')
    print('[selftest] regeo payload status =', geo.regeo_payload(TARGET)['status'])


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        _selftest()
    else:
        print('这是 mitmproxy addon，用：mitmdump -p 8080 -s python/location_rewrite.py')
        print('当前落点：', TARGET['wgs'], TARGET.get('address'))
