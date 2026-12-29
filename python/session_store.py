"""Shared, fail-closed mutations for the local session cache."""
import json
import os
import tempfile
import threading
import time
import warnings

_LOCAL = threading.RLock()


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
    deadline = time.monotonic() + timeout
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
        except OSError:
            if time.monotonic() > deadline:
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


def update_sessions(path, mutate, timeout=10):
    """Return False without replacing the original on lock or storage errors."""
    with _LOCAL:
        lock = tmp = None
        try:
            lock = _file_lock(path, timeout)
            if lock is None:
                raise TimeoutError()
            try:
                with open(path, encoding="utf-8") as src:
                    data = json.load(src)
            except FileNotFoundError:
                data = {}
            if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
                raise ValueError()
            mutate(data)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                    dir=os.path.dirname(path), prefix=".session-", delete=False) as dst:
                tmp = dst.name
                json.dump(data, dst, ensure_ascii=False, indent=1)
                dst.flush()
                os.fsync(dst.fileno())
            os.replace(tmp, path)
            tmp = None
            return True
        except (OSError, ValueError) as exc:
            warnings.warn("会话缓存未更新：" + type(exc).__name__, RuntimeWarning)
            return False
        finally:
            _file_unlock(lock)
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    warnings.warn("无法清理临时缓存文件", RuntimeWarning)


def forget_accounts(path, phones):
    selected = set(phones)
    def remove(data):
        for key in list(data):
            if data[key].get("phone") in selected:
                del data[key]
    return update_sessions(path, remove)
