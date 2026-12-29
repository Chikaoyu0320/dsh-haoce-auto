# -*- coding: utf-8 -*-
"""好策定位：坐标系换算 + 常用落点 + 上报 payload 构造。

逆向依据（haoce.apk 4.3.6，www/app-service.js）：
  - 采集：uni.getLocation({type:"wgs84"})  → {latitude, longitude}
  - 逆地理：GET https://restapi.amap.com/v3/geocode/regeo
        ?key=<A_MAP_KEY>&location=<lng>,<lat>&extensions=all
        结果格式化成 {latitude, longitude, location: desc, address: name,
                     provName, cityName, countyName, adcode, prov, city, county}
  - 上报：POST /api/v2/userLog/save  body = {text: AES-CBC(json)}
        actionType="location", content=JSON.stringify(上面那个对象)
        roomId, roomUserPaperId；服务端 code==0 才算拿到定位授权

重要（逆向结论）：App 虽然用 uni.getLocation({type:"wgs84"}) 采集，
但随后把这个 WGS84 点直接当 GCJ-02 丢给 AMap regeo（没做换算），
而最终上报的 latitude/longitude 取自 regeo 返回的 POI 坐标（GCJ-02）。
所以 content 里的坐标口径实际是 GCJ-02（POI 点），location 是 "POI名+附近"，
address 是 省+市+区+街道+门牌 拼起来的字符串。
"""

import math
import os

A = 6378245.0
EE = 0.00669342162296594323


def _out_of_china(lng, lat):
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _tlat(x, y):
    r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    r += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return r


def _tlng(x, y):
    r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return r


def wgs84_to_gcj02(lng, lat):
    if _out_of_china(lng, lat):
        return lng, lat
    dlat = _tlat(lng - 105.0, lat - 35.0)
    dlng = _tlng(lng - 105.0, lat - 35.0)
    rad = lat / 180.0 * math.pi
    magic = 1 - EE * math.sin(rad) ** 2
    sqrtm = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((A * (1 - EE)) / (magic * sqrtm) * math.pi)
    dlng = (dlng * 180.0) / (A / sqrtm * math.cos(rad) * math.pi)
    return lng + dlng, lat + dlat


def gcj02_to_wgs84(lng, lat):
    g = wgs84_to_gcj02(lng, lat)
    return lng * 2 - g[0], lat * 2 - g[1]


def haversine(lng1, lat1, lng2, lat2):
    r = 6371000.0
    la1, lo1 = math.radians(lat1), math.radians(lng1)
    la2, lo2 = math.radians(lat2), math.radians(lng2)
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ---------------------------------------------------------------- 预设落点
# 这里默认只放一个**示例坐标**，不是任何真实考场。
# 想用在哪就自己加：把 gcj / wgs 换成你实测的点，location / address 等字段
# 填高德逆地理返回的文本（坐标与地址成对，别只改一半）。
# 也可以不改这里，直接给 action=location 传 lat / lng / coord。
PRESETS = {
    '示例点': {
        'gcj': (116.397477, 39.908692),
        'wgs': (116.391294, 39.907206),
        'location': '示例位置附近',
        'address': '示例地址',
        'provName': '示例省',
        'cityName': '示例市',
        'countyName': '示例区',
        'adcode': '000000',
    },
}


def preset(name):
    p = PRESETS.get(name)
    if not p:
        raise KeyError(f'没有这个预设落点：{name}，可选 {list(PRESETS)}')
    return p


# ---------------------------------------------------------------- 考场定位范围
def parse_location_str(s):
    """解析考场配置的 locationStr：'lng,lat|lng,lat[|lng,lat...]'。

    实测：有的考场是 2 个角点（矩形对角），有的是 3 个或更多角点。
    统一定义为「所有角点的最小包围矩形（bbox）」：
      - 2 点：正好是对角
      - 3+ 点：多出来的角点都落在对角确定的矩形上/内
    返回 {'min_lng','max_lng','min_lat','max_lat','points','kind'}，解析不了返回 None。
    """
    if not s or not isinstance(s, str):
        return None
    parts = [p for p in s.strip().split('|') if p.strip()]
    if len(parts) < 2:
        return None
    pts = []
    for p in parts:
        try:
            lng, lat = (float(x) for x in p.split(','))
            pts.append((lng, lat))
        except Exception:
            return None
    lngs = [x for x, _ in pts]
    lats = [y for _, y in pts]
    return {
        'min_lng': min(lngs), 'max_lng': max(lngs),
        'min_lat': min(lats), 'max_lat': max(lats),
        'points': pts,
        'kind': 'rect' if len(pts) == 2 else 'polygon',
    }


def check_rect(rect, lng, lat):
    """判断点是否在考场定位矩形内（边界算内）。返回 {'inside', 'reason'}。"""
    if not rect:
        return {'inside': True, 'reason': '无定位范围'}
    inside = (rect['min_lng'] <= lng <= rect['max_lng']
              and rect['min_lat'] <= lat <= rect['max_lat'])
    if inside:
        return {'inside': True, 'reason': '在范围内'}
    # 给一句人话：往哪边偏了多少米
    cx = (rect['min_lng'] + rect['max_lng']) / 2
    cy = (rect['min_lat'] + rect['max_lat']) / 2
    d = haversine(cx, cy, lng, lat)
    d_lng = abs(lng - cx)
    d_lat = abs(lat - cy)
    side = []
    if lng < rect['min_lng']:
        side.append('偏西')
    elif lng > rect['max_lng']:
        side.append('偏东')
    if lat < rect['min_lat']:
        side.append('偏南')
    elif lat > rect['max_lat']:
        side.append('偏北')
    return {
        'inside': False,
        'reason': f"{'、'.join(side) or '偏离'}，距矩形中心约 {round(d)} m",
        'center': [round(cx, 6), round(cy, 6)],
        'delta_lng': round(d_lng, 6),
        'delta_lat': round(d_lat, 6),
    }


# ---------------------------------------------------------------- 在线逆地理
# App 里写死的高德 key（www/app-service.js: A_MAP_KEY），web 服务类型，可直接调
AMAP_KEY = os.environ.get('AMAP_WEB_KEY', '')  # 自己申请的高德 Web 服务 key
AMAP_REGEO = 'https://restapi.amap.com/v3/geocode/regeo'


def reverse_geocode(lng, lat, timeout=8):
    """按 App 的同一个接口逆地理，返回 App 那个格式化对象。失败抛异常。

    参数是 GCJ-02（高德口径）。调用方自己换算。
    """
    import requests

    s = requests.Session()
    s.trust_env = False
    params = {
        'key': AMAP_KEY,
        'location': f'{lng:.6f},{lat:.6f}',
        'extensions': 'all',
        's': 'rsx',
        'platform': 'WXJS',
        'appname': AMAP_KEY,
        'sdkversion': '1.2.0',
        'logversion': '2.0',
    }
    r = s.get(AMAP_REGEO, params=params, timeout=timeout)
    d = r.json()
    if str(d.get('status')) != '1':
        raise RuntimeError(f"regeo 失败：{d.get('info')} {d.get('infocode')}")
    rg = d.get('regeocode') or {}
    ac = rg.get('addressComponent') or {}
    pois = rg.get('pois') or []
    poi = pois[0] if pois else {}
    roads = ac.get('roads') or []
    road_name = (roads[0].get('name') if roads else '') or ''
    street_no = ac.get('streetNumber') or {}
    addr = ''.join([
        ac.get('province') or '',
        ac.get('city') or '',
        ac.get('district') or '',
        (street_no.get('street') or '') + (street_no.get('number') or ''),
    ])
    ad = str(ac.get('adcode') or '')
    return {
        'latitude': float(lat),
        'longitude': float(lng),
        'location': (poi.get('name') or road_name or '') + '附近',
        'address': addr,
        'provName': ac.get('province') or '',
        'cityName': ac.get('city') or '',
        'countyName': ac.get('district') or '',
        'adcode': ad,
        'prov': ad[:2].ljust(12, '0') if ad else '',
        'city': ad[:4].ljust(12, '0') if ad else '',
        'county': ad[:6].ljust(12, '0') if ad else '',
    }


def build_content(p, coord='gcj'):
    """按 app 里 u() 的格式化逻辑拼出 content 对象。

    源码：prov = adcode.substring(0,2).padEnd(12,'0')
          city = adcode.substring(0,4).padEnd(12,'0')
          county = adcode.substring(0,6).padEnd(12,'0')
    """
    lng, lat = p['wgs'] if coord == 'wgs' else p['gcj']
    ad = str(p.get('adcode') or '')
    return {
        'latitude': lat,
        'longitude': lng,
        'location': p.get('location') or '',
        'address': p.get('address') or '',
        'provName': p.get('provName') or '',
        'cityName': p.get('cityName') or '',
        'countyName': p.get('countyName') or '',
        'adcode': ad,
        'prov': ad[:2].ljust(12, '0') if ad else '',
        'city': ad[:4].ljust(12, '0') if ad else '',
        'county': ad[:6].ljust(12, '0') if ad else '',
    }


def regeo_payload(p):
    """AMap regeo 响应体（status=1 的成功形态），网络层改写时直接替换。"""
    ac = {
        'province': p.get('provName') or '',
        'city': p.get('cityName') or '',
        'district': p.get('countyName') or '',
        'adcode': p.get('adcode') or '',
        'streetNumber': {'street': '', 'number': ''},
        'roads': [],
    }
    lng, lat = p['gcj']
    return {
        'status': '1',
        'info': 'OK',
        'infocode': '10000',
        'regeocode': {
            'formatted_address': f"{ac['province']}{ac['city']}{ac['district']}{p.get('address')}",
            'addressComponent': ac,
            'roads': [],
            'pois': [{
                'name': p.get('address') or '',
                'address': p.get('address') or '',
                'location': f'{lng},{lat}',
                'distance': '0',
            }],
        },
    }


if __name__ == '__main__':
    import json
    import sys
    name = sys.argv[1] if len(sys.argv) > 1 else '示例点'
    p = preset(name)
    print(json.dumps({
        'preset': name,
        'content_wgs': build_content(p, 'wgs'),
        'content_gcj': build_content(p, 'gcj'),
    }, ensure_ascii=False, indent=1))
