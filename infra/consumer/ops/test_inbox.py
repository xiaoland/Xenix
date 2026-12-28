from email.message import EmailMessage
import unittest

from inbox import matching_code, tagged_address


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
        raw = message.as_bytes()
        self.assertEqual(matching_code(raw, sender, first), "123456")
        self.assertIsNone(matching_code(raw, sender, second))
        self.assertIsNone(matching_code(raw, "another@example.org", first))
        message.replace_header("Subject", "other message")
        self.assertIsNone(matching_code(message.as_bytes(), sender, first))
