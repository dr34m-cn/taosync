import datetime
import json
import logging
import os
import sys
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from common.LNG import G
from common.config import getConfig
from common.dataPaths import data_path


def get_app_timezone():
    """Return ZoneInfo from TZ env when it names a valid IANA zone.

    On minimal musl systems (e.g. stock OpenWrt without /usr/share/zoneinfo),
    libc localtime ignores Python's bundled tzdata and falls back to UTC.
    Using ZoneInfo explicitly keeps log timestamps and daily filenames aligned
    with the configured scheduler timezone.
    """
    tz_name = os.environ.get('TZ', '').strip()
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except (ValueError, ZoneInfoNotFoundError, OSError):
            pass
    return None


def app_now():
    tz = get_app_timezone()
    return datetime.datetime.now(tz) if tz is not None else datetime.datetime.now()


def _make_formatter(fmt, tz):
    formatter = logging.Formatter(fmt)
    if tz is not None:
        formatter.converter = lambda secs=None: datetime.datetime.fromtimestamp(
            time.time() if secs is None else secs,
            tz,
        ).timetuple()
    return formatter


# 日志规定
def setLogger(cusLevel=None):
    cfg = getConfig()
    level_list = [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL]
    level_int = cfg['server']['log_level']
    consoleLevelInt = cfg['server']['console_level']
    logger = logging.getLogger()
    if cusLevel is None:
        level = level_list[level_int]
    else:
        level = level_list[cusLevel]
    consoleLevel = level_list[consoleLevelInt]
    logger.setLevel(level=level)
    tz = get_app_timezone()
    now = datetime.datetime.now(tz) if tz is not None else datetime.datetime.now()
    log_file = str(data_path('log', 'sys_%s.log' % (datetime.datetime.strftime(now, '%Y-%m-%d'))))
    stream_handlers = [h for h in logger.handlers if getattr(h, '_taosync_stream_handler', False)]
    file_handlers = [h for h in logger.handlers if getattr(h, '_taosync_file_handler', False)]
    if not stream_handlers and not getattr(sys.stderr, '_taosync_log_sink', False):
        # Preserve external handlers (such as the desktop GUI memory log handler),
        # while replacing a bare default handler if nothing has been configured yet.
        # In console=False desktop builds where sys.stderr is already bridged into
        # the GUI log buffer, avoid adding a StreamHandler that would duplicate
        # every warning/error line back into that same buffer as ERROR.
        unmanaged = [h for h in logger.handlers if not getattr(h, '_taosync_external_handler', False)]
        if len(unmanaged) == 1 and not file_handlers:
            logger.removeHandler(unmanaged[0])
        formatter = _make_formatter('%(asctime)s %(levelname)s %(message)s', tz)
        handlerStream = logging.StreamHandler()
        handlerStream.setLevel(consoleLevel)
        handlerStream.setFormatter(formatter)
        handlerStream._taosync_stream_handler = True
        logger.addHandler(handlerStream)
    elif stream_handlers:
        for handler in stream_handlers:
            handler.setLevel(consoleLevel)
            handler.setFormatter(_make_formatter('%(asctime)s %(levelname)s %(message)s', tz))
    for old_file in file_handlers:
        logger.removeHandler(old_file)
        try:
            old_file.close()
        except Exception:
            pass
    handlerFile = logging.FileHandler(log_file, encoding='utf-8')
    handlerFile.setLevel(level)
    formatter = _make_formatter('%(asctime)s %(filename)s[line:%(lineno)d] %(levelname)s %(message)s', tz)
    handlerFile.setFormatter(formatter)
    handlerFile._taosync_file_handler = True
    logger.addHandler(handlerFile)


def get_post_data(self):
    post_data = self.request.arguments
    post_data = {x: post_data.get(x)[0].decode("utf-8") for x in post_data.keys()}
    if not post_data:
        post_data = self.request.body.decode('utf-8')
        if post_data and post_data != '':
            post_data = json.loads(post_data)
        else:
            post_data = {}
    return post_data


def result_map(*dt):
    # code：200-成功，500-失败
    # 成功 ResultMap() or ResultMap(data) or ResultMap(msg, 200)
    # 失败 ResultMap(msg, 500)
    lenDt = len(dt)
    result = {
        "code": 200 if lenDt <= 1 else dt[1],
        "data": dt[0] if lenDt == 1 else None,
        "msg": G('success') if lenDt <= 1 else dt[0]
    }
    return json.dumps(result, ensure_ascii=False)
