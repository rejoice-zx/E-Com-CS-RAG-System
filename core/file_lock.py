# -*- coding: utf-8 -*-
"""
文件读写保护模块 - 跨平台文件锁、JSON 原子写入、损坏文件隔离
"""

import json
import os
import time
import logging
from datetime import datetime
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

if os.name == 'nt':
    import msvcrt

    def _lock_fd(fd: int):
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_fd(fd: int):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock_fd(fd: int):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_fd(fd: int):
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """跨平台文件锁

    是否上锁由操作系统的锁决定，而不是看 .lock 文件是否存在。
    进程崩溃后系统会自动释放锁，残留的 .lock 文件不影响下次写入。
    """

    def __init__(self, filepath: str, timeout: float = 10.0):
        self.filepath = filepath
        self.timeout = timeout
        self.lockfile = filepath + '.lock'
        self.fd: Optional[int] = None

    def acquire(self) -> bool:
        """获取锁"""
        start_time = time.time()

        while True:
            fd = None
            try:
                fd = os.open(self.lockfile, os.O_CREAT | os.O_RDWR)
                _lock_fd(fd)
                self.fd = fd
                return True
            except OSError:
                # 锁被其他进程或线程占用
                if fd is not None:
                    os.close(fd)
                if time.time() - start_time >= self.timeout:
                    logger.warning("获取文件锁超时: %s", self.lockfile)
                    return False
                time.sleep(0.05)

    def release(self):
        """释放锁"""
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            _unlock_fd(fd)
        except OSError:
            logger.exception("释放文件锁失败: %s", self.lockfile)
        finally:
            os.close(fd)

        # Windows 上其他进程正打开锁文件时删除会失败，因此删除是安全的；
        # Unix 上删除会让等待者锁住已失效的文件，所以保留锁文件。
        if os.name == 'nt':
            try:
                os.remove(self.lockfile)
            except OSError:
                pass

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError(f"无法获取文件锁: {self.lockfile}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


def with_file_lock(filepath: str, timeout: float = 10.0):
    """文件锁装饰器"""
    def decorator(func):
        def wrapper(*args, **kwargs):
            lock = FileLock(filepath, timeout)
            with lock:
                return func(*args, **kwargs)
        return wrapper
    return decorator


def _retry_if_busy(action):
    """Windows 上文件正被读取时，替换和删除会失败，短暂重试"""
    for attempt in range(20):
        try:
            return action()
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def remove_file(filepath: str):
    """删除文件，文件不存在时忽略"""
    try:
        _retry_if_busy(lambda: os.remove(filepath))
    except FileNotFoundError:
        pass


def update_json(filepath: str, change: Callable[[dict], Any]) -> Any:
    """加锁读取 JSON 对象，交给 change 修改后写回；文件不存在时从空对象开始
    
    change 抛出异常或文件内容损坏时不写入。返回 change 的返回值。
    """
    with FileLock(filepath, timeout=5.0):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        result = change(data)
        atomic_write_json(filepath, data)
        return result


def atomic_write_json(filepath: str, data: Any):
    """原子写入 JSON：先写临时文件再替换，写到一半崩溃也不会损坏原文件"""
    atomic_write_bytes(filepath, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))


def atomic_write_bytes(filepath: str, data: bytes):
    """原子写入二进制内容"""
    tmp_path = f"{filepath}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

        _retry_if_busy(lambda: os.replace(tmp_path, filepath))
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def quarantine_file(filepath: str) -> Optional[str]:
    """把无法解析的文件改名保留，避免随后的保存覆盖掉原始内容

    Returns:
        备份文件路径，失败返回 None
    """
    backup_path = f"{filepath}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    try:
        os.replace(filepath, backup_path)
        logger.error("文件已损坏，原内容保留在: %s", backup_path)
        return backup_path
    except OSError:
        logger.exception("备份损坏文件失败: %s", filepath)
        return None
