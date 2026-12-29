"""好策考试客户端（exam.haoce.com / adm.haoce.com）。

与阅读模块分开：阅读走 api/base.py，考试走这里。

核心事实（都是实测挖出来的，改动前先看清楚）：
  1. 鉴权：auth.haoce.com/oauth/token，Basic kaodehao:kaodehao + MD5(密码)
  2. 业务接口返回的 data 是 AES-CBC 密文，base64 编码
     key = haoce_exam_20231  iv = haoce_exam_iv_10  （16 字节，不是 32）
  3. 上行加密必须注入 currentTimeMillis，漏了就返回 500 系统异常
  4. 开考用 roomUserPaperId，不是 roomId
  5. 答题字段是 content（单字母），不是 contentArray —— contentArray 只给多选题
  6. 人脸真正的开关是 userLog/save + actionType:face_compare
     face/saveOriginalPhoto 只存原图，返回 code 0 但 faceState 不变，是干扰项
  7. 交卷有 submitMinLimit（常见 30 分钟）门槛

token 会缓存到 session.json，避免每次调用都重新登录把手机端踢下线。
"""

import base64
import hashlib
import json
import os
import random
import threading
import time

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AUTH_BASE = 'https://auth.haoce.com'
ADM_BASE = 'https://adm.haoce.com'
AES_KEY = b'haoce_exam_20231'
AES_IV = b'haoce_exam_iv_10'
BASIC = 'a2FvZGVoYW86a2FvZGVoYW8='  # kaodehao:kaodehao
# 设备标识：好策是单设备登录。这里默认给一个占位值；实际使用请用配置 deviceId
# （或环境变量 HAOCE_DEVICE_ID）填自己手机的 deviceId，避免和别人设备撞在一起。
DEFAULT_DEVICE = os.environ.get('HAOCE_DEVICE_ID', '000000000000000')

SESSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'exam_session.json')

# ---------------------------------------------------------------- 网络容错参数
# 好策的 auth/admin 域名会间歇性连不上（ConnectTimeout / SSL EOF），且多账号
# 同时跑时各账号互不阻塞。这里把「连接超时」设短一点（握手快失败才能多试几轮），
# 「读超时」留给慢接口；重试次数从 3 提到 MAX_RETRIES，退避带随机抖动，
# 避免几个账号在同一秒一起重试砸同一个域名。
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 30
MAX_RETRIES = 3
RETRY_BACKOFF = (1.5, 3.0, 5.0)
# 单次请求（一次 login 或一次接口调用）的总时长预算（秒）：到点就不再重试
NETWORK_BUDGET = 60
# 单次请求内如果发生 token 过期：最多重登 1 次（防死循环）
RELOGIN_LIMIT = 1


class ExamError(RuntimeError):
    pass


class NetworkError(ExamError):
    """网络层失败（超时、TLS EOF、连接被拒），调用方可以重试。"""
    pass


_CACHE_LOCK = threading.RLock()


def _backoff(i):
    """第 i 次重试前等多久：指数退避 + 随机抖动。"""
    base = RETRY_BACKOFF[min(i, len(RETRY_BACKOFF) - 1)]
    return base * (0.7 + random.random() * 0.6)


def _atomic_write_json(path, data):
    """写 JSON：先写临时文件再 os.replace，避免多进程并发写出半截文件。"""
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _file_lock(path, timeout=10):
    """跨进程文件锁（Windows msvcrt / POSIX fcntl）。返回可关闭的锁对象。"""
    lock_path = path + '.lock'
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    fh = open(lock_path, 'a+b')
    try:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b'0')   # msvcrt.locking 要锁真实存在的字节
            fh.flush()
    except Exception:
        pass
    deadline = time.time() + timeout
    while True:
        try:
            if os.name == 'nt':
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except Exception:
            if time.time() > deadline:
                fh.close()
                return None
            time.sleep(0.05)


def _file_unlock(fh):
    if not fh:
        return
    try:
        if os.name == 'nt':
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


# ---------------------------------------------------------------- 加解密

def decrypt(blob):
    """解开服务端 data 字段。不是密文就原样返回。"""
    if not isinstance(blob, str) or len(blob) < 20:
        return blob
    try:
        raw = base64.b64decode(blob)
    except Exception:
        return blob
    if len(raw) % 16:
        return blob
    d = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV)).decryptor()
    out = d.update(raw) + d.finalize()
    try:
        u = padding.PKCS7(128).unpadder()
        text = (u.update(out) + u.finalize()).decode('utf-8')
        return json.loads(text)
    except Exception:
        return blob


def encrypt(obj):
    """上行加密。currentTimeMillis 必须注入，缺了服务端报 500。"""
    body = dict(obj)
    body['currentTimeMillis'] = int(time.time() * 1000)
    raw = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    p = padding.PKCS7(128).padder()
    padded = p.update(raw) + p.finalize()
    e = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV)).encryptor()
    ct = e.update(padded) + e.finalize()
    return {'text': base64.b64encode(ct).decode()}


# ---------------------------------------------------------------- 客户端

class ExamClient:
    def __init__(self, phone, password, device_id=DEFAULT_DEVICE, use_cache=True):
        self.phone = str(phone or '')
        self.password = str(password or '')
        self.device_id = device_id or DEFAULT_DEVICE
        self.use_cache = use_cache
        self.token = None
        self.s = requests.Session()
        self.s.trust_env = False  # 别让系统代理拦本地/国内直连

    # ---- token 缓存：避免反复登录把手机端踢掉 ----

    def _cache_key(self):
        return hashlib.sha1(f'{self.phone}|{self.device_id}'.encode()).hexdigest()[:16]

    def _load_cache(self):
        if not self.use_cache or not os.path.exists(SESSION_FILE):
            return None
        with _CACHE_LOCK:
            try:
                with open(SESSION_FILE, encoding='utf-8') as f:
                    data = json.load(f)
                item = data.get(self._cache_key())
                if not item:
                    return None
                if item.get('expire_at', 0) < time.time() + 60:
                    return None
                return item.get('token')
            except Exception:
                return None

    def _save_cache(self, token, ttl=1800):
        """写 token 缓存。多账号/多进程同时写时串行化 + 原子替换，避免互相覆盖。"""
        if not self.use_cache:
            return
        fh = _file_lock(SESSION_FILE)
        try:
            with _CACHE_LOCK:
                data = {}
                if os.path.exists(SESSION_FILE):
                    try:
                        with open(SESSION_FILE, encoding='utf-8') as f:
                            data = json.load(f)
                        if not isinstance(data, dict):
                            data = {}
                    except Exception:
                        data = {}
                data[self._cache_key()] = {
                    'token': token,
                    'expire_at': time.time() + ttl,
                    'phone': self.phone,
                    'device_id': self.device_id,
                    'saved_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                }
                os.makedirs(os.path.dirname(SESSION_FILE), exist_ok=True)
                _atomic_write_json(SESSION_FILE, data)
        except Exception:
            pass
        finally:
            _file_unlock(fh)

    def _drop_cache(self):
        """删掉这个账号的缓存 token。token 被服务端判过期时必须调，否则下次还会用旧的。"""
        if not self.use_cache:
            return
        fh = _file_lock(SESSION_FILE)
        try:
            with _CACHE_LOCK:
                if not os.path.exists(SESSION_FILE):
                    return
                with open(SESSION_FILE, encoding='utf-8') as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    return
                data.pop(self._cache_key(), None)
                _atomic_write_json(SESSION_FILE, data)
        except Exception:
            pass
        finally:
            _file_unlock(fh)

    def login(self, force=False, retries=None):
        """登录拿 token。网络抖动（ConnectTimeout/SSL EOF）自动退避重试；
        账号密码错（业务错误）立刻失败，不重试。"""
        if not self.phone or not self.password:
            raise ExamError('缺少好策账号密码')
        if not force:
            cached = self._load_cache()
            if cached:
                self.token = cached
                return self.token
        pw_hash = hashlib.md5(self.password.encode()).hexdigest()
        n = MAX_RETRIES if retries is None else max(1, int(retries))
        last = None
        t0 = time.time()
        for i in range(n):
            try:
                r = self.s.post(
                    AUTH_BASE + '/oauth/token',
                    data={'username': self.phone, 'password': pw_hash, 'grant_type': 'password'},
                    headers={
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'Authorization': 'Basic ' + BASIC,
                    },
                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                )
                try:
                    j = r.json()
                except Exception:
                    raise NetworkError(f'登录返回非 JSON：HTTP {r.status_code} {r.text[:200]}')
                tok = j.get('access_token')
                if not tok:
                    # 密码错/账号不存在这类是业务错误，重试没用
                    raise ExamError(f'登录失败：{j.get("error_description") or j.get("msg") or j}')
                self.token = tok
                ttl = int(j.get('expires_in') or 1800)
                self._save_cache(tok, ttl=max(300, ttl - 120))
                return tok
            except ExamError:
                raise
            except Exception as e:
                last = e
                if i + 1 < n and time.time() - t0 < NETWORK_BUDGET:
                    time.sleep(_backoff(i))
                else:
                    break
        raise NetworkError(f'登录请求失败（{i + 1} 次尝试，{round(time.time() - t0)}s）：{str(last)[:200]}')

    def headers(self, json_body=False):
        h = {
            'Authorization': 'Bearer ' + (self.token or ''),
            'deviceId': self.device_id,
            'version': '4.3.6',
            'networkType': 'wifi',
        }
        if json_body:
            h['Content-Type'] = 'application/json'
        return h

    # ---- 底层请求 ----

    TOKEN_EXPIRED_CODES = (-1, '-1', 401, '401')

    def _is_token_expired(self, body):
        """判断响应是不是 token 失效。

        好策返回的是 code=-1 + msg=「登录信息已过期，请重新登录」，
        而且 data 里是一句 Invalid token 明文 —— 不是密文，别去解。
        """
        if not isinstance(body, dict):
            return False
        msg = str(body.get('msg') or '')
        if '过期' in msg or '登录' in msg and '失效' in msg:
            return True
        code = body.get('code')
        if str(code) in ('-1', '401', '40100'):
            return True
        data = body.get('data')
        return isinstance(data, str) and 'invalid token' in data.lower()

    def _request(self, method, path, retries=None, **kw):
        """发请求。三件事都在这层处理：

        1. 网络抖动（ConnectTimeout / SSL EOF）→ 退避重试，最多 MAX_RETRIES 次
        2. token 失效 → 强制重登一次再发（只一次，防死循环）
        3. 重试用尽 → 抛 NetworkError（调用方可继续重试）
        """
        url = path if path.startswith('http') else ADM_BASE + path
        last = None
        relogged = 0
        n = MAX_RETRIES if retries is None else max(1, int(retries))
        t0 = time.time()
        for i in range(n):
            try:
                if method == 'GET':
                    r = self.s.get(url, headers=self.headers(),
                                   timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), **kw)
                else:
                    r = self.s.post(url, headers=self.headers(True),
                                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), **kw)
                try:
                    body = r.json()
                except Exception:
                    raise ExamError(f'返回非 JSON：HTTP {r.status_code} {r.text[:200]}')

                # token 过期：清缓存、重登、立刻重发（最多 RELOGIN_LIMIT 次）
                if self._is_token_expired(body):
                    if relogged >= RELOGIN_LIMIT:
                        raise ExamError(f'{path}：重新登录后 token 仍被拒（{body.get("msg")}）')
                    relogged += 1
                    self._drop_cache()
                    self.login(force=True)
                    continue
                return body
            except ExamError:
                raise
            except Exception as e:
                last = e
                if i + 1 < n and time.time() - t0 < NETWORK_BUDGET:
                    time.sleep(_backoff(i))
                else:
                    break
        raise NetworkError(f'{path} 请求失败（{i + 1} 次尝试，{round(time.time() - t0)}s）：{str(last)[:200]}')

    def get(self, path, **kw):
        return self._request('GET', path, **kw)

    def post(self, path, **kw):
        return self._request('POST', path, **kw)

    @staticmethod
    def payload(resp):
        """取 data 并解密。"""
        if not isinstance(resp, dict):
            return resp
        d = resp.get('data')
        return decrypt(d)

    @staticmethod
    def ok(resp):
        return isinstance(resp, dict) and str(resp.get('code')) in ('0', '200')

    # ---- 业务接口 ----

    def exam_list(self, status=None, size=50):
        resp = self.get(f'/api/v2/exam/list?size={size}')
        data = self.payload(resp) or {}
        records = []
        if isinstance(data, dict):
            records = data.get('records') or []
        elif isinstance(data, list):
            records = data
        records = [r for r in records if isinstance(r, dict)]
        if status is not None:
            records = [r for r in records if str(r.get('status')) == str(status)]
        return records

    def exam_select(self, room_id):
        """考场详情 + 试卷 + 我的状态。room_id 是考场 id，不是 paper id。"""
        resp = self.get(f'/api/v2/exam/select/{room_id}')
        data = self.payload(resp)
        if not isinstance(data, dict):
            raise ExamError(f'选卷失败：{resp.get("msg") or resp}')
        return data

    def exam_start(self, room_user_paper_id):
        """开考。必须用 roomUserPaperId。返回 {timeLimit, deductTime, startTime, forbidden, overtime}。"""
        resp = self.post(f'/api/v2/exam/start/{room_user_paper_id}')
        data = self.payload(resp)
        if not isinstance(data, dict):
            raise ExamError(f'开考失败：{resp.get("msg") or resp}')
        return data

    def campus_network_check(self, room_user_paper_id):
        """校园网校验：GET /api/v2/exam/campusNetwork/check/{roomUserPaperId}。

        App 在进入考场前和答题过程中都会调它，返回 data 里是
        {passed: bool, campusNetworkLimit: '0'|'1'}。
        campusNetworkLimit=1 且 passed=false 时前端会拦下不让进考场。
        """
        resp = self.get(f'/api/v2/exam/campusNetwork/check/{room_user_paper_id}')
        data = self.payload(resp)
        return {
            'ok': self.ok(resp),
            'passed': data.get('passed') if isinstance(data, dict) else None,
            'campusNetworkLimit': data.get('campusNetworkLimit') if isinstance(data, dict) else None,
            'data': data,
            'code': resp.get('code') if isinstance(resp, dict) else None,
            'msg': resp.get('msg') if isinstance(resp, dict) else None,
        }

    def answer_list(self, room_user_paper_id):
        resp = self.get(f'/api/v2/examAnswer/list/{room_user_paper_id}')
        data = self.payload(resp)
        return data if isinstance(data, list) else []

    def save_answer(self, room_user_paper_id, room_id, index, question_uuid,
                    content=None, content_array=None):
        """写一题答案。

        单选题/选词填空/匹配/阅读：content 传选项字母（'B'）
        多选题：content_array 传字母列表
        主观题：content 传整段文字
        —— 上一场 0 分就是单字母塞进了 contentArray，服务端读 content 拿到空串，全判错。
        """
        body = {
            'index': index,
            'questionUuid': question_uuid,
            'roomId': room_id,
            'roomUserPaperId': room_user_paper_id,
        }
        if content_array is not None:
            body['contentArray'] = content_array
        if content is not None:
            body['content'] = content
        resp = self.post('/api/v2/examAnswer/answer', data=json.dumps(encrypt(body)))
        if not self.ok(resp):
            raise ExamError(f'答题失败 idx={index}：{resp.get("code")} {resp.get("msg")}')
        return resp

    def submit(self, room_user_paper_id, submit_type='selfSubmit'):
        resp = self.post(f'/api/examAnswer/submit/{room_user_paper_id}?submitType={submit_type}')
        if not self.ok(resp):
            raise ExamError(f'交卷失败：{resp.get("code")} {resp.get("msg")}')
        return resp

    def result(self, room_user_paper_id):
        resp = self.get(f'/api/v2/userPaper/result/{room_user_paper_id}')
        if not self.ok(resp):
            return {'error': resp.get('msg'), 'code': resp.get('code')}
        return self.payload(resp)

    # ---- 通用 userLog/save ----
    # App 所有「客户端证据」都走这一条：POST /api/v2/userLog/save
    #   body = {text: AES-CBC(json)}
    #   json = {actionType, roomId, roomUserPaperId, ...字段, currentTimeMillis}
    # actionType 取值（app-service.js 里出现过的）：
    #   location / promise_accept / face_compare / face_capture / screen_in /
    #   screen_out / screen_record / screen_pin_exit / exit_fullscreen /
    #   simulator_detection / hook_detection / floating_detection /
    #   floating_detection_reject / illegal_input / event_frame /
    #   window_monitor_status / no_operation
    # 服务端返回 code==0 才算成功。

    def save_user_log(self, action_type, room_id=None, room_user_paper_id=None, **fields):
        """通用 userLog 上报。fields 会原样进加密 JSON（content/status/eventId…）。

        返回 {'ok': bool, 'code': ..., 'msg': ..., 'raw': resp}
        """
        if not action_type:
            raise ExamError('缺少 actionType')
        body = {'actionType': action_type}
        if room_id not in (None, ''):
            body['roomId'] = room_id
        if room_user_paper_id not in (None, ''):
            body['roomUserPaperId'] = room_user_paper_id
        body.update(fields)
        resp = self.post('/api/v2/userLog/save', data=json.dumps(encrypt(body)))
        return {
            'ok': self.ok(resp),
            'code': resp.get('code') if isinstance(resp, dict) else None,
            'msg': resp.get('msg') if isinstance(resp, dict) else None,
            'raw': resp,
        }

    def confirm_user_log(self, action_type, room_id=None, room_user_paper_id=None, **fields):
        """userLog/confirm：App 用来确认一条日志（比如断线提示确认）。

        逆向：/api/v2/userLog/confirm 与 save 同一套 AES 报文格式。
        返回 {'ok', 'code', 'msg', 'raw'}。
        """
        if not action_type:
            raise ExamError('缺少 actionType')
        body = {'actionType': action_type}
        if room_id not in (None, ''):
            body['roomId'] = room_id
        if room_user_paper_id not in (None, ''):
            body['roomUserPaperId'] = room_user_paper_id
        body.update(fields)
        resp = self.post('/api/v2/userLog/confirm', data=json.dumps(encrypt(body)))
        return {
            'ok': self.ok(resp),
            'code': resp.get('code') if isinstance(resp, dict) else None,
            'msg': resp.get('msg') if isinstance(resp, dict) else None,
            'raw': resp,
        }

    def report_location(self, room_id, room_user_paper_id, content):
        """上报定位。content 传定位对象 dict 或已序列化的 JSON 字符串。"""
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        return self.save_user_log('location', room_id, room_user_paper_id, content=text)

    # ---- 诚信承诺 ----

    def sign_promise(self, room_id, room_user_paper_id):
        return self.save_user_log('promise_accept', room_id, room_user_paper_id)['ok']

    # ---- 人脸 ----

    def upload_face_photo(self, image_bytes):
        """上传原图。注意：这一步只存图，不改 faceState，别被 code 0 骗了。"""
        b64 = 'data:image/jpeg;base64,' + base64.b64encode(image_bytes).decode()
        resp = self.post('/api/face/saveOriginalPhoto', json={'base64Image': b64})
        return self.ok(resp)

    def upload_cos(self, image_bytes, filename='face.jpg', retries=None):
        """上传图片到 COS（/cos/upload），返回 {ok, url, key, name}；网络抖动会重试。"""
        h = self.headers()
        h.pop('Content-Type', None)
        n = MAX_RETRIES if retries is None else max(1, int(retries))
        last = None
        for i in range(n):
            try:
                r = self.s.post(
                    'https://adm.haoce.com/cos/upload',
                    files={'file': (filename, image_bytes, 'image/jpeg')},
                    headers=h, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                try:
                    j = r.json()
                except Exception:
                    return {'ok': False, 'error': f'COS 返回非 JSON：{r.text[:200]}', 'status': r.status_code}
                d = j.get('data') or {}
                ok = r.status_code == 200 and j.get('code') == 0 and bool(d.get('link') or d.get('name'))
                return {'ok': ok, 'url': d.get('link') or '', 'key': d.get('name') or '',
                        'name': d.get('originName') or '', 'raw': j if not ok else None}
            except Exception as e:
                last = e
                if i + 1 < n:
                    time.sleep(_backoff(i))
        return {'ok': False, 'error': f'COS 上传失败（{n} 次重试）：{str(last)[:200]}'}

    def verify_face_server(self, image_bytes):
        """服务端人脸验证（/api/face/saveOriginalPhoto）。

        返回 {ok, msg, code, data}；ok=True 表示服务端检测到人脸并接受这张照片。
        这是上报 face_compare 之前必须通过的服务器校验。
        """
        b64 = 'data:image/jpeg;base64,' + base64.b64encode(image_bytes).decode()
        resp = self.post('/api/face/saveOriginalPhoto', json={'base64Image': b64})
        ok = bool(resp.get('success')) and resp.get('code') == 0
        return {'ok': ok, 'code': resp.get('code'), 'msg': resp.get('msg') or '',
                'data': resp.get('data') or {}, 'raw': resp}

    def report_face_compare(self, room_id, room_user_paper_id, status=0, content=''):
        """上报人脸比对结果（actionType=face_compare）。

        status 必须来自服务器验证结果：0=服务器验证通过，1=失败。
        content 传服务器返回的图片 URL（/cos/upload 的 link）。
        """
        r = self.save_user_log(
            'face_compare', room_id, room_user_paper_id,
            status=status, content=content,
        )
        data = self.payload(r['raw']) or {}
        return {'ok': r['ok'], 'raw': r['raw'], 'data': data}
