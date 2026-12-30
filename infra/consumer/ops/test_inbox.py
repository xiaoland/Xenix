from email.message import EmailMessage
import unittest

from inbox import login_mail, tagged_address


class InboxTests(unittest.TestCase):
    def test_real_login_template_only_for_the_requested_recipient(self):
        base = "checks@example.org"
        first = tagged_address(base)
        second = tagged_address(base)
        self.assertNotEqual(first, second)
        message = EmailMessage()
        message["Subject"] = "Xenix 登录验证码"
        message["From"] = sender = "login@example.org"
        message["To"] = first
        message.set_content("你的 Xenix 登录验证码是 123456，5 分钟内有效。")
        message["Message-ID"] = "<mail-id@test.invalid>"
        raw = message.as_bytes()
        self.assertEqual(login_mail(raw, sender, first), ("123456", "Message-ID=<mail-id@test.invalid>"))
        self.assertEqual(login_mail(raw, sender, second), (None, "Message-ID=<mail-id@test.invalid> unexpected_to"))
        self.assertIn("unexpected_from", login_mail(raw, "another@example.org", first)[1])
        message.replace_header("Subject", "other message")
        self.assertIn("unexpected_subject", login_mail(message.as_bytes(), sender, first)[1])
