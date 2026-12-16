
import asyncio

from core.application import Application
from core.config import load_config


async def main():
    config = load_config()
    app = Application(config)

    await app.start()

    try:
        sent = await app.client.send_chat_message(
            "AivisVoiceBridgeのチャット送信テストです。"
        )

        print("メッセージ送信成功" if sent else "メッセージ送信未確認")

    finally:
        await app.stop()


if __name__ == "__main__":
    asyncio.run(main())
