"""JSON-lines bridge to the existing PanDL process."""

import itertools
import json
import logging
import os
import subprocess
import threading
import time
from concurrent.futures import Future, TimeoutError

log = logging.getLogger(__name__)


class PanError(RuntimeError):
    pass


class PanEngine:
    def __init__(self, binary, data_dir, download_dir, version, on_completed=None, key=None):
        self.on_completed = on_completed
        self.command = [str(binary), '-data', str(data_dir), '-download', str(download_dir),
                        '-app-version', version]
        self.key = key
        self.process = None
        self.readers = set()
        self.lock = threading.RLock()
        self.closed = False
        self.sequence = itertools.count(1)
        self.pending = {}

    def start(self):
        if self.closed:
            raise PanError('网盘引擎已关闭')
        if self.process and self.process.poll() is None:
            return self.process
        try:
            env = os.environ.copy()
            env.pop('PAN_ENGINE_KEY', None)
            if self.key:
                env['PAN_ENGINE_KEY'] = self.key
            # Upstream diagnostics on stderr can contain signed provider URLs.
            process = subprocess.Popen(self.command, env=env, stderr=subprocess.DEVNULL, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       text=True, encoding='utf-8', bufsize=1,
                                       # Web handles terminal Ctrl+C and requests an orderly shutdown.
                                       start_new_session=os.name == 'posix',
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as exc:
            raise PanError('网盘引擎尚未启动') from exc
        self.process = process
        reader = threading.Thread(target=self.read, args=(process,), daemon=True, name='pan-rpc')
        self.readers.add(reader)
        reader.start()
        return process

    def read(self, process):
        failure = '网盘引擎已退出'
        try:
            for line in process.stdout:
                message = json.loads(line)
                if message.get('event') == 'tasks' and self.on_completed:
                    for item in message['data']['updated']:
                        if item['status'] == 'completed':
                            try:
                                self.on_completed(item)
                            except Exception:
                                # A storage error must not break unrelated RPCs.
                                log.error('Cannot record completed share file')
                if message.get('event') == 'fatal':
                    failure = message['data']
                with self.lock:
                    future = self.pending.pop((process, message.get('id')), None)
                if future is None:
                    continue
                if message.get('error'):
                    future.set_exception(PanError(message['error']))
                else:
                    future.set_result(message.get('result'))
        except (OSError, ValueError):
            log.exception('读取网盘引擎响应失败')
        finally:
            process.stdout.close()
            with self.lock:
                for key in list(self.pending):
                    if key[0] is process:
                        self.pending.pop(key).set_exception(PanError(failure))
                self.readers.discard(threading.current_thread())

    def call(self, method, *, timeout=45, **params):
        future = Future()
        with self.lock:
            process = self.start()
            request_id = next(self.sequence)
            key = process, request_id
            self.pending[key] = future
            try:
                self.send(process, request_id, method, params)
            except OSError as exc:
                self.pending.pop(key, None)
                raise PanError('网盘引擎连接已关闭') from exc
        try:
            return future.result(timeout=timeout)
        except TimeoutError as exc:
            with self.lock:
                self.pending.pop(key, None)
                if not self.closed:
                    try:
                        self.send(process, 0, 'cancel', {'request': request_id})
                    except OSError:
                        pass
            raise PanError('网盘请求超时') from exc

    @staticmethod
    def send(process, request_id, method, params):
        process.stdin.write(json.dumps({'id': request_id, 'method': method, 'params': params}) + '\n')
        process.stdin.flush()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            process = self.process
            readers = tuple(self.readers)
            if process is None:
                return
            requested = False
            if process.poll() is None:
                try:
                    self.send(process, 0, 'shutdown', {})
                    requested = True
                except OSError:
                    pass  # Still reap the child below, then report the failed shutdown.
        try:
            code = process.wait(timeout=5)
            if not requested or code != 0:
                raise PanError(f'网盘引擎关闭异常（退出码 {code}）')
        except subprocess.TimeoutExpired as exc:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise PanError('网盘引擎关闭超时，已强制终止') from exc
        finally:
            process.stdin.close()
            # The last completion events can outlive the child. Do not release
            # the state directory while a reader is still committing records.
            deadline = time.monotonic() + 5
            for reader in readers:
                reader.join(max(0, deadline - time.monotonic()))
                if reader.is_alive():
                    raise PanError('等待网盘引擎末批事件超时')
