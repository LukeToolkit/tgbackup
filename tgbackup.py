import asyncio
import time
import pandas as pd
from telethon import TelegramClient
from telethon.tl.types import User, Chat, Channel
from telethon.errors import ChatAdminRequiredError

# ================== CONFIG ==================
OUTPUT_FILE = "tg_backup.xlsx"
MAX_GROUP_MEMBERS = 20

MAX_RPS = 15          # 目标：每秒最多 API 调用数
MAX_CONCURRENCY = 5  # 同时在飞的请求数
# ============================================

semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
last_calls = []
last_print = 0


async def rate_limited_call(coro):
    global last_print

    async with semaphore:
        now = time.monotonic()

        # 清理 1 秒前的调用记录
        while last_calls and now - last_calls[0] > 1:
            last_calls.pop(0)

        # 如果 1 秒内调用次数已满，等待
        if len(last_calls) >= MAX_RPS:
            sleep_time = 1 - (now - last_calls[0])
            if sleep_time > 0:
                await asyncio.sleep(sleep_time)

        result = await coro
        call_time = time.monotonic()
        last_calls.append(call_time)

        # ===== 实时打印 RPS（最多每 0.5 秒一次）=====
        if call_time - last_print > 0.5:
            rps = len(last_calls)
            inflight = MAX_CONCURRENCY - semaphore._value
            print(f"[RPS] {rps:>2} req/s | in-flight: {inflight}")
            last_print = call_time

        return result


def strip_timezone(df: pd.DataFrame) -> pd.DataFrame:
    for col in df.columns:
        if pd.api.types.is_datetime64tz_dtype(df[col]):
            df[col] = df[col].dt.tz_convert(None)
    return df


async def login(client: TelegramClient):
    await client.connect()

    if not await client.is_user_authorized():
        phone = input("Enter your phone number (with country code): ").strip()
        await client.send_code_request(phone)

        code = input("Enter the login code you received: ").strip()
        try:
            await client.sign_in(phone=phone, code=code)
        except Exception:
            password = input("Enter your 2FA password: ").strip()
            await client.sign_in(password=password)


async def main():
    print("=== Telegram Backup Tool (15 rps + live monitor) ===")

    api_id = int(input("Enter api_id: ").strip())
    api_hash = input("Enter api_hash: ").strip()

    client = TelegramClient("tgbackup_session", api_id, api_hash)
    await login(client)

    print("✅ Logged in, fetching dialogs...")

    dialogs = await rate_limited_call(client.get_dialogs())
    total = len(dialogs)
    print(f"🔍 Found {total} dialogs")

    rows = []
    processed = 0

    for dialog in dialogs:
        processed += 1
        entity = dialog.entity
        last_msg = dialog.message
        last_time = last_msg.date if last_msg else None

        print(f"[{processed}/{total}] {dialog.name}")

        # ----------- Private Chat -----------
        if isinstance(entity, User):
            rows.append({
                "chat_type": "dm",
                "chat_name": dialog.name,
                "user_nickname": entity.first_name or "",
                "tg_handle": f"@{entity.username}" if entity.username else "",
                "last_message_time": last_time
            })

        # ----------- Group / Channel --------
        elif isinstance(entity, (Chat, Channel)):
            try:
                count = await rate_limited_call(
                    client.get_participants(entity, limit=0)
                )
                member_count = count.total
            except ChatAdminRequiredError:
                print("  ⚠️ No permission to read members, skipped")
                continue
            except Exception:
                print("  ⚠️ Failed to get member count, skipped")
                continue

            if member_count > MAX_GROUP_MEMBERS:
                print(f"  ⏭ Skipped large group ({member_count} members)")
                continue

            try:
                # 强制走一次限速器
                await rate_limited_call(asyncio.sleep(0))

                async for user in client.iter_participants(entity):
                    rows.append({
                        "chat_type": "group",
                        "chat_name": dialog.name,
                        "user_nickname": user.first_name or "",
                        "tg_handle": f"@{user.username}" if user.username else "",
                        "last_message_time": last_time
                    })
            except Exception as e:
                print(f"  ⚠️ Failed to read members: {e}")
                continue

    if not rows:
        print("⚠️ No data collected")
        return

    df = pd.DataFrame(rows)
    df.sort_values(by="last_message_time", inplace=True)
    df = strip_timezone(df)

    with pd.ExcelWriter(OUTPUT_FILE, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Chats", index=False)

    print(f"✅ Backup completed: {OUTPUT_FILE}")


if __name__ == "__main__":
    asyncio.run(main())
