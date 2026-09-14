"""SMTP transport. Never log credentials, recipients, links, or exceptions."""
from email.message import EmailMessage
from html import escape
import smtplib
import ssl
from urllib.parse import urlencode, urlsplit

from app.config import settings
from app.observability import instrument


class MailDeliveryError(Exception):
    pass


def validate_mail_settings():
    url = urlsplit(settings.public_frontend_url)
    if not settings.smtp_host or not settings.smtp_from or "@" not in settings.smtp_from:
        raise MailDeliveryError("寄信服務尚未設定，請聯絡管理者")
    if url.scheme not in {"http", "https"} or not url.netloc or url.query or url.fragment or url.username:
        raise MailDeliveryError("寄信服務網址設定無效")
    if settings.app_env in {"staging", "production"} and (url.scheme != "https" or not settings.smtp_tls):
        raise MailDeliveryError("正式寄信服務需要 HTTPS 與 SMTP TLS")


@instrument("email")
def send_account_email(email: str, raw_token: str, purpose: str, minutes: int):
    validate_mail_settings()
    title = "驗證 Email" if purpose == "verify_email" else "重設密碼"
    query = "verify_email_token" if purpose == "verify_email" else "reset_password_token"
    link = settings.public_frontend_url.rstrip("/") + "/?" + urlencode({query: raw_token})
    message = EmailMessage()
    message["Subject"] = f"VoCare {title}"
    message["From"] = settings.smtp_from
    message["To"] = email
    message.set_content(f"您好：\n請使用以下連結{title}：\n{link}\n連結將於 {minutes} 分鐘後到期，只能使用一次。\n若您未提出此要求，請忽略本信。VoCare 不會要求您回信提供密碼。")
    message.add_alternative(f'<html lang="zh-Hant"><body><h1>VoCare {title}</h1><p>請點選連結完成{title}。</p><p><a href="{escape(link, quote=True)}">{title}</a></p><p>連結將於 {minutes} 分鐘後到期，只能使用一次。</p><p>若您未提出此要求，請忽略本信。請勿回信提供密碼。</p></body></html>', subtype="html")
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.ehlo()
            if settings.smtp_tls:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException):
        raise MailDeliveryError("寄信服務暫時無法使用，請稍後重試") from None
