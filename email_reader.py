"""Optional Gmail intake and transport diagnostics. Connections are operator-triggered."""

import email
import imaplib
import queue
import smtplib
import socket
import ssl
import threading
from email import policy
from email.utils import parseaddr

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 587
TIMEOUT = 5


def resolve(host, port):
    result = queue.Queue(maxsize=1)

    def lookup():
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as error:
            result.put(error)

    threading.Thread(target=lookup, daemon=True).start()
    try:
        addresses = result.get(timeout=TIMEOUT)
    except queue.Empty:
        raise OSError(f"DNS timed out for {host}. Check your network's DNS.") from None
    if isinstance(addresses, OSError) or not addresses:
        raise OSError(f"Could not resolve {host}. Check your network's DNS.")
    return addresses[0]


def connect_socket(address, timeout):
    family, socket_type, protocol, _, destination = address
    connection = socket.socket(family, socket_type, protocol)
    connection.settimeout(timeout)
    try:
        connection.connect(destination)
        return connection
    except OSError:
        connection.close()
        raise


class GmailIMAP(imaplib.IMAP4_SSL):
    def __init__(self, address):
        self.address = address
        super().__init__(IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)

    def _create_socket(self, timeout):
        connection = connect_socket(self.address, timeout)
        try:
            return self.ssl_context.wrap_socket(connection, server_hostname=IMAP_HOST)
        except OSError:
            connection.close()
            raise


class GmailSMTP(smtplib.SMTP):
    def __init__(self, address):
        self.address = address
        super().__init__(SMTP_HOST, SMTP_PORT, timeout=TIMEOUT)

    def _get_socket(self, host, port, timeout):
        return connect_socket(self.address, timeout)


def _require_enabled(settings):
    if not settings.email_enabled:
        raise ValueError("The Gmail adapter is disabled.")
    if not settings.gmail_address or not settings.gmail_password:
        raise ValueError("Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD to use Gmail intake.")


def health(settings):
    if not settings.email_enabled:
        return ["Gmail adapter disabled."]
    results = []
    if not settings.gmail_address or not settings.gmail_password:
        results.append("Gmail credentials are missing.")
    for label, host, port in (("IMAP", IMAP_HOST, IMAP_PORT), ("SMTP", SMTP_HOST, SMTP_PORT)):
        try:
            address = resolve(host, port)
        except OSError as error:
            results.append(f"{label} {port}: {error}")
            continue
        try:
            with connect_socket(address, TIMEOUT):
                results.append(f"{label} {port}: TCP reachable.")
        except OSError:
            results.append(f"{label} {port}: connection failed. Check the firewall, VPN or network policy.")
    return results


def fetch_latest_customer_email(settings):
    _require_enabled(settings)
    try:
        address = resolve(IMAP_HOST, IMAP_PORT)
    except OSError as error:
        raise ValueError(str(error)) from None
    try:
        with GmailIMAP(address) as mailbox:
            try:
                mailbox.login(settings.gmail_address, settings.gmail_password)
            except imaplib.IMAP4.error:
                raise ValueError("Gmail IMAP sign-in failed. Check the address and App Password.") from None
            if mailbox.select("INBOX", readonly=True)[0] != "OK":
                raise ValueError("Gmail could not open the inbox.")
            status, found = mailbox.uid("search", None, "UNSEEN")
            if status != "OK":
                raise ValueError("Gmail could not search for unread messages.")
            ids = found[0].split() if found and found[0] else []
            if not ids:
                return None
            status, data = mailbox.uid("fetch", ids[-1], "(BODY.PEEK[])")
            if status != "OK":
                raise ValueError("Gmail could not fetch the newest unread message.")
            raw = next((item[1] for item in data if isinstance(item, tuple) and isinstance(item[1], bytes)), None)
            if not raw:
                raise ValueError("Gmail returned an empty message.")
            message = email.message_from_bytes(raw, policy=policy.default)
            part = message.get_body(preferencelist=("plain",))
            body = part.get_content().strip() if part else ""
            sender = parseaddr(message.get("From", ""))[1]
            if not body or not sender:
                raise ValueError("The message has no plain-text body or valid sender.")
            return {"text": body, "customer_email": sender}
    except (OSError, imaplib.IMAP4.abort):
        raise ValueError("Gmail IMAP port 993 failed or timed out. Check the firewall, VPN or network policy.") from None
    except imaplib.IMAP4.error:
        raise ValueError("Gmail IMAP could not complete the mailbox operation.") from None


def send_smtp_reply(settings, recipient, text):
    """Use the explicitly enabled SMTP fallback for a reviewed customer reply."""
    from email.message import EmailMessage

    _require_enabled(settings)
    try:
        message = EmailMessage()
        message["From"] = settings.gmail_address
        message["To"] = recipient
        message["Subject"] = "Update on your support request"
        message.set_content(text)
        address = resolve(SMTP_HOST, SMTP_PORT)
        with GmailSMTP(address) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(settings.gmail_address, settings.gmail_password)
            refused = smtp.send_message(message)
            return not refused
    except (OSError, ValueError, smtplib.SMTPException):
        return False


def verify_smtp(settings):
    """Check SMTP TLS and authentication without sending a message."""
    _require_enabled(settings)
    try:
        address = resolve(SMTP_HOST, SMTP_PORT)
    except OSError as error:
        raise ValueError(str(error)) from None
    try:
        with GmailSMTP(address) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(settings.gmail_address, settings.gmail_password)
    except smtplib.SMTPAuthenticationError:
        raise ValueError("Gmail SMTP sign-in failed. Check the address and App Password.") from None
    except (OSError, smtplib.SMTPException):
        raise ValueError("Gmail SMTP port 587 failed or timed out. Check the firewall, VPN or network policy.") from None
    return "SMTP TLS and authentication succeeded."
