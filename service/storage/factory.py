from service.storage.drivers.aliyun import AliyunDriveDriver
from service.storage.drivers.ftp import FtpDriver
from service.storage.drivers.local import LocalDriver
from service.storage.drivers.s3 import S3Driver
from service.storage.drivers.sftp import SftpDriver
from service.storage.drivers.smb import SmbDriver
from service.storage.drivers.webdav import WebDavDriver


DRIVER_TYPES = {
    "local": LocalDriver,
    "smb": SmbDriver,
    "ftp": FtpDriver,
    "sftp": SftpDriver,
    "webdav": WebDavDriver,
    "aliyun": AliyunDriveDriver,
    "s3": S3Driver,
}

SECRET_FIELDS = {
    "local": set(),
    "smb": {"password"},
    "ftp": {"password"},
    "sftp": {"password", "private_key", "private_key_passphrase"},
    "webdav": {"password"},
    "aliyun": {"client_secret", "refresh_token", "refresh_proof", "access_token"},
    "s3": {"secret_access_key"},
}


def createDriver(
    driverType,
    config,
    save_config=None,
    load_config=None,
    refresh_lock=None,
    auth_version=None,
):
    driver_class = DRIVER_TYPES.get(driverType)
    if driver_class is None:
        raise ValueError("unsupported storage driver: {}".format(driverType))
    if driverType == "aliyun":
        return driver_class(
            config,
            save_config=save_config,
            load_config=load_config,
            refresh_lock=refresh_lock,
            auth_version=auth_version,
        )
    return driver_class(config)


def getDriverTypes():
    # A crypt view needs an existing driver instance, built by the engine.
    return [*DRIVER_TYPES, 'crypt']
