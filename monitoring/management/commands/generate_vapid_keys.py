from cryptography.hazmat.primitives import serialization
from django.core.management.base import BaseCommand
from py_vapid import Vapid
from py_vapid.utils import b64urlencode


class Command(BaseCommand):
    help = "Generate one VAPID key pair for Web Push environment variables."

    def handle(self, *args, **options):
        vapid = Vapid()
        vapid.generate_keys()
        private_bytes = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
        public_bytes = vapid.public_key.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        self.stdout.write(f"VAPID_PUBLIC_KEY={b64urlencode(public_bytes)}")
        self.stdout.write(f"VAPID_PRIVATE_KEY={b64urlencode(private_bytes)}")
        self.stderr.write("Keep VAPID_PRIVATE_KEY secret and back it up with the rest of .env.")
