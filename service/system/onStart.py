"""
@Author：dr34m
@Date  ：2024/8/16 14:26 
"""
import logging
import os

from common import sqlInit, commonService, locales
from common.config import DEFAULT_PASSWORD, getConfig
from common.dataPaths import data_dir, data_path
from common.LNG import G
from service.syncJob.jobService import initJob
from service.system import logJobService


def init():
    os.makedirs(data_dir(), exist_ok=True)
    os.makedirs(data_path('log'), exist_ok=True)
    # 读取语言包
    locales.initLang()
    # 初始化日志
    commonService.setLogger()
    logger = logging.getLogger()
    # 初始化数据库，没有则创建
    passwd = sqlInit.init_sql()
    generated_password = None
    if passwd is not None:
        if getConfig()['server']['password'] == DEFAULT_PASSWORD:
            generated_password = passwd
            msg = G('admin_password_generated').format(passwd)
        else:
            msg = G('admin_password_configured')
        logger.critical(msg)
    logger.info(G('init_sql'))
    # 启动日志文件与任务定时清理任务
    logJobService.startJob()
    # 修改异常中止状态，启动任务
    initJob()
    return {
        'generated_password': generated_password,
    }
