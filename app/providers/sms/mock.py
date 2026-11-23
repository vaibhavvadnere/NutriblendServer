"""
mock.py — Default provider. Sends nothing. In development it logs the OTP so
you can test locally; in production it logs only the masked number, never the code.
"""

import logging

from app.core.config import settings
from app.providers.sms.base import SMSProvider
from app.utils.phone import mask

logger = logging.getLogger("nutriblend.sms")


class MockProvider(SMSProvider):
    name = "mock"
    requires_network = False

    async def send_otp(self, mobile_number: str, otp: str) -> None:
        if settings.is_production:
            # Never write a live code to production logs: anyone who can read
            # them could sign in as this user while the OTP is valid.
            logger.info("SMS not sent (mock provider) to %s", mask(mobile_number))
            return
        logger.info("[DEV OTP] mobile=%s otp=%s", mobile_number, otp)
        print(f"[DEV OTP] OTP {otp} for {mobile_number} (mock provider — no real SMS sent)")
