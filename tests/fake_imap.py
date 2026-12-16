"""Minimal in-memory IMAP server stand-in for imaplib.IMAP4_SSL."""

from email import message_from_bytes, policy
import imaplib


class FakeIMAP:
    password = "secret"
    mailboxes: dict[str, dict[int, bytes]] = {}
    uidvalidity = 1
    peeked_only = True

    def __init__(self, host, port, ssl_context=None, timeout=None):
        self.host = host
        self._folder = None

    def login(self, user, password):
        if password != self.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b"logged in"]

    def logout(self):
        return "BYE", [b""]

    def select(self, folder, readonly=False):
        assert readonly, "mailbox must be opened read-only"
        name = folder.strip('"')
        if name not in self.mailboxes:
            return "NO", [b"no such mailbox"]
        self._folder = name
        return "OK", [str(len(self.mailboxes[name])).encode()]

    def response(self, code):
        return code, [str(self.uidvalidity).encode()]

    def uid(self, command, *args):
        box = self.mailboxes[self._folder]
        if command == "SEARCH":
            if args[1] == "UID":
                start = int(args[2].split(":")[0])
                uids = [u for u in box if u >= start] or [max(box)]
            else:
                uids = list(box)
            return "OK", [" ".join(str(u) for u in sorted(uids)).encode()]
        if command == "FETCH":
            uids, what = args
            assert "PEEK" in what, "must not mark mails as read"
            out = []
            for uid in (int(u) for u in uids.split(",")):
                raw = box[uid]
                if "HEADER.FIELDS" in what:
                    msg = message_from_bytes(raw, policy=policy.default)
                    header = (
                        f"Subject: {msg['Subject']}\r\nFrom: {msg['From']}\r\n\r\n"
                    ).encode()
                    out.append((f"{uid} (UID {uid} BODY[HEADER] {{1}}".encode(), header))
                else:
                    out.append((f"{uid} (UID {uid} BODY[] {{1}}".encode(), raw))
                out.append(b")")
            return "OK", out
        raise AssertionError(command)
