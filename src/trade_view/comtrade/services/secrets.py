import base64
import hashlib
from cryptography.fernet import Fernet, InvalidToken
from trade_view.comtrade.core.config import settings

def _fernet() -> Fernet:
    if not settings.app_secret_key:
        from fastapi import HTTPException
        raise HTTPException(409, "请设置 TRADE_VIEW_APP_SECRET_KEY 并重启。已有密钥库请沿用原 APP_SECRET_KEY。")
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.app_secret_key.encode("utf-8")).digest())
    return Fernet(key)

def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")

def decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def credential_status(db) -> dict:
    """Report local storage/decryption state without exposing a value or its length."""
    from fastapi import HTTPException
    from trade_view.comtrade.db.models import Setting

    row = db.get(Setting, "comtrade_api_key_enc")
    saved = bool(row and row.value)
    message = None
    state = "missing"
    if saved:
        try:
            usable = bool(decrypt_secret(row.value))
        except HTTPException:
            usable = False
        state = "saved" if usable else "unreadable"
        if not usable:
            message = "已保存，当前服务无法解密。请核对原 TRADE_VIEW_APP_SECRET_KEY 或重新输入订阅密钥。"
    return {"api_key_configured": saved, "api_key_state": state, "api_key_message": message,
            "api_key_reveal_supported": True}
