from contextlib import contextmanager
import functools
import logging
import sqlite3
import threading

from common.LNG import G
from common.config import getConfig

# 保留旧名称以兼容外部引用，已不再使用
RUN_FLAG = False
# 串行化所有数据库访问（可重入，允许已持锁的代码再次调用数据库函数）
DB_LOCK = threading.RLock()
_POOL_DEPTH = 0
_POOLED_IN_USE = 0
_POOLED_CONN = None
_POOLED_DB = None


def _open_connection(dbname, *, shared=False):
    conn = sqlite3.connect(dbname, timeout=30, check_same_thread=not shared) if shared else sqlite3.connect(dbname, timeout=30)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()
        if isinstance(mode, (tuple, list)) and mode and isinstance(mode[0], str) and mode[0].lower() == "wal":
            conn.execute("PRAGMA synchronous=NORMAL")
    except (sqlite3.Error, AttributeError, TypeError):
        pass
    return conn


def _close_pooled_locked():
    global _POOLED_CONN, _POOLED_DB
    conn = _POOLED_CONN
    _POOLED_CONN = None
    _POOLED_DB = None
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass


@contextmanager
def connection_scope():
    """Reuse one serialized SQLite connection across a sync/retry run, closing it on exit."""
    global _POOL_DEPTH
    with DB_LOCK:
        _POOL_DEPTH += 1
    try:
        yield
    finally:
        with DB_LOCK:
            _POOL_DEPTH = max(0, _POOL_DEPTH - 1)
            if _POOL_DEPTH == 0 and _POOLED_IN_USE == 0:
                _close_pooled_locked()


def connect_sql(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        global _POOLED_CONN, _POOLED_DB, _POOLED_IN_USE
        with DB_LOCK:
            cfg = getConfig()
            dbname = cfg['db']['dbname']
            reuse = _POOL_DEPTH > 0 and dbname != ':memory:'
            if reuse and _POOLED_IN_USE == 0:
                if _POOLED_CONN is not None and _POOLED_DB != dbname:
                    _close_pooled_locked()
                if _POOLED_CONN is None:
                    _POOLED_CONN = _open_connection(dbname, shared=True)
                    _POOLED_DB = dbname
                conn = _POOLED_CONN
                _POOLED_IN_USE += 1
                try:
                    return func(conn, *args, **kwargs)
                except sqlite3.Error:
                    if conn is _POOLED_CONN:
                        try:
                            if getattr(conn, 'in_transaction', False):
                                conn.rollback()
                        except sqlite3.Error:
                            pass
                        _close_pooled_locked()
                    raise
                except Exception:
                    if conn is _POOLED_CONN and getattr(conn, 'in_transaction', False):
                        try:
                            conn.rollback()
                        except sqlite3.Error:
                            _close_pooled_locked()
                    raise
                finally:
                    _POOLED_IN_USE = max(0, _POOLED_IN_USE - 1)
                    if _POOLED_IN_USE == 0:
                        if conn is _POOLED_CONN and getattr(conn, 'in_transaction', False):
                            try:
                                conn.rollback()
                            except sqlite3.Error:
                                _close_pooled_locked()
                        if _POOL_DEPTH == 0:
                            _close_pooled_locked()
            conn = None
            try:
                conn = _open_connection(dbname)
                return func(conn, *args, **kwargs)
            finally:
                if conn:
                    conn.close()

    return wrapper


@connect_sql
def fetchall(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        return cursor.fetchall()
    finally:
        cursor.close()


@connect_sql
def fetch_first_val(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        rst = cursor.fetchone()
        return rst[0]
    finally:
        cursor.close()


@connect_sql
def fetchall_to_table(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        rst = cursor.fetchall()
        columns = [column[0] for column in cursor.description]
    finally:
        cursor.close()
    results = []
    for row in rst:
        results.append(dict(zip(columns, row)))
    return results


def fetchall_to_page(sql, params=None):
    if params is None:
        params = {}
    sql_end = ''
    pageSize = params['pageSize'] if 'pageSize' in params else None
    pageNum = params['pageNum'] if 'pageNum' in params else None
    if pageNum is None or pageSize is None:
        return fetchall_to_table(sql, params)
    else:
        sql_end += ' limit :pageSize offset :offset'
        params['offset'] = (int(pageNum) - 1) * int(pageSize)
    dataList = fetchall_to_table(sql + sql_end, params)
    count = fetch_first_val(sql.replace('*', 'count(id)'), params)
    return {
        'dataList': dataList,
        'count': count
    }


@connect_sql
def execute_insert(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        lastId = cursor.lastrowid
        conn.commit()
    except sqlite3.IntegrityError as e:
        logger = logging.getLogger()
        logger.exception(e)
        raise Exception(G('same_exists'))
    finally:
        cursor.close()
    return lastId


@connect_sql
def execute_manny(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.executemany(query, params)
        conn.commit()
    finally:
        cursor.close()


@connect_sql
def execute_update(conn, query, params=()):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        conn.commit()
    finally:
        cursor.close()


def check_and_add_sql(sql, params, data):
    """
    检查字段并自动生成sql
    :param sql: 初始sql
    :param params: 参数列表，例如['sort','remark']
    :param data: 入参对象
    :return 生成的sql
    """
    flag = 0
    for item in params:
        if item in data:
            sql += " {}=:{},".format(item, item)
            flag += 1
    if flag == 0 or 'id' not in data:
        raise Exception(G('lost_part'))
    sql = sql[:-1]
    sql += " where id=:id"
    return sql
