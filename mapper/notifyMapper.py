from common import sqlBase


def getNotifyList(needEnable=False):
    """
    获取通知配置列表
    :param needEnable:
    :return:
    """
    return sqlBase.fetchall_to_table(f"select * from notify{' where enable = 1' if needEnable else ''}")


def getWxPusherParams(notifyId):
    rows = sqlBase.fetchall_to_table('select params from notify where id=? and method=9', (notifyId,))
    return rows[0]['params'] if rows else None


def addNotify(notify):
    """
    新增通知配置
    :param notify:
    :return:
    """
    sqlBase.execute_insert("insert into notify(enable, method, params, onlyFailed, remark) "
                           "values (:enable, :method, :params, :onlyFailed, :remark)", notify)


def editNotify(notify):
    """
    编辑通知配置
    :param notify:
    :return:
    """
    # Older clients do not send common fields; preserve them on edit.
    fields = [key for key in ('enable', 'method', 'params', 'onlyFailed', 'remark') if key in notify]
    sqlBase.execute_update('update notify set ' + ', '.join(f'{key}=:{key}' for key in fields) + ' where id=:id', notify)


def updateNotifyStatus(notifyId, enable):
    """
    更新通知配置状态
    :param notifyId:
    :param enable:
    :return:
    """
    sqlBase.execute_update("update notify set enable=? where id=?", (enable, notifyId))


def deleteNotify(notifyId):
    """
    删除通知配置
    :param notifyId:
    :return:
    """
    sqlBase.execute_update("delete from notify where id=?", (notifyId,))
