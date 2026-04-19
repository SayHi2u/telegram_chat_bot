import asyncio
import logging
import sqlite3
import html
import os
from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest

# ================= 配置区 =================
BOT_TOKEN = "你的BOT_TOKEN写在这里"
GROUP_ID = -100123456789  # 替换为你的超级群组(话题群)ID

# 【终极防线】获取当前脚本的绝对路径，确保后台运行(Daemon)时数据库不迷路
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "bot_data.db")
# ==========================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# --- 数据库初始化与操作 ---
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS topics 
                 (user_id INTEGER PRIMARY KEY, topic_id INTEGER, is_banned INTEGER DEFAULT 0, 
                 full_name TEXT, username TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS messages 
                 (user_msg_id INTEGER, topic_msg_id INTEGER, user_id INTEGER)''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_user_msg ON messages(user_msg_id)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_topic_msg ON messages(topic_msg_id)')
    conn.commit()
    conn.close()


def get_user_topic(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT topic_id, is_banned FROM topics WHERE user_id=?", (user_id,))
    res = c.fetchone()
    conn.close()
    return res


def set_user_topic(user_id, topic_id, full_name, username):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO topics (user_id, topic_id, is_banned, full_name, username) 
                 VALUES (?, ?, 0, ?, ?)''', (user_id, topic_id, full_name, username))
    conn.commit()
    conn.close()


def set_ban_status(user_id, status):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE topics SET is_banned=? WHERE user_id=?", (status, user_id))
    conn.commit()
    conn.close()


def save_msg_mapping(user_msg_id, topic_msg_id, user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO messages (user_msg_id, topic_msg_id, user_id) VALUES (?, ?, ?)",
              (user_msg_id, topic_msg_id, user_id))
    conn.commit()
    conn.close()


def get_topic_msg_id(user_msg_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT topic_msg_id FROM messages WHERE user_msg_id=?", (user_msg_id,))
    res = c.fetchone()
    conn.close()
    return res[0] if res else None


def get_user_msg_id(topic_msg_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT user_msg_id, user_id FROM messages WHERE topic_msg_id=?", (topic_msg_id,))
    res = c.fetchone()
    conn.close()
    return res


def get_user_by_topic(topic_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT user_id FROM topics WHERE topic_id=?", (topic_id,))
    res = c.fetchone()
    conn.close()
    return res[0] if res else None


# --- 核心自愈组件：创建新话题与置顶 ---
async def create_new_topic(user_id: int, full_name: str, username: str) -> int:
    safe_name = full_name[:20] if full_name else "Unknown"
    topic_name = f"{safe_name} ({user_id})"
    username_str = username or "无"

    topic = await bot.create_forum_topic(chat_id=GROUP_ID, name=topic_name)
    topic_id = topic.message_thread_id

    set_user_topic(user_id, topic_id, full_name, username_str)

    safe_full_name = html.escape(full_name or "Unknown")
    info_text = (f"👤 昵称：{safe_full_name}\n"
                 f"🆔 ID：<code>{user_id}</code>\n"
                 f"🔗 用户名：@{username_str}")
    info_msg = await bot.send_message(chat_id=GROUP_ID, message_thread_id=topic_id,
                                      text=info_text, parse_mode="HTML")
    await bot.pin_chat_message(chat_id=GROUP_ID, message_id=info_msg.message_id)
    return topic_id


# ================= 逻辑 1：处理私聊消息 =================
@dp.message(F.chat.type == "private")
async def handle_private_message(message: types.Message):
    user_id = message.from_user.id
    user_data = get_user_topic(user_id)

    if user_data and user_data[1] == 1:
        return  # 被拉黑用户直接静音

    topic_id = user_data[0] if user_data else None

    # 定义补发函数，保持逻辑一致性
    async def try_copy(target_topic_id):
        reply_to = None
        if message.reply_to_message:
            mapped_msg_id = get_topic_msg_id(message.reply_to_message.message_id)
            if mapped_msg_id:
                reply_to = mapped_msg_id

        return await bot.copy_message(
            chat_id=GROUP_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
            message_thread_id=target_topic_id,
            reply_to_message_id=reply_to
        )

    # 1. 全新用户
    if not topic_id:
        try:
            topic_id = await create_new_topic(user_id, message.from_user.full_name, message.from_user.username)
            copied_msg = await try_copy(topic_id)
            save_msg_mapping(message.message_id, copied_msg.message_id, user_id)
            return
        except Exception as e:
            logging.error(f"全新建档失败: {e}")
            return

    # 2. 已有记录用户，尝试发送并监听异常
    try:
        copied_msg = await try_copy(topic_id)
        save_msg_mapping(message.message_id, copied_msg.message_id, user_id)
    except TelegramBadRequest as e:
        err_str = str(e).lower()
        # 【拦截防线】如果报错是因为你删除了话题
        if any(keyword in err_str for keyword in
               ["thread not found", "message thread", "topic deleted", "topic closed"]):
            logging.warning(f"话题已失效，为用户 {user_id} 启动自愈重建...")
            try:
                new_topic_id = await create_new_topic(user_id, message.from_user.full_name, message.from_user.username)
                # 【终极补发】强制用新 ID 再发一次，确保消息不丢失
                copied_msg = await try_copy(new_topic_id)
                save_msg_mapping(message.message_id, copied_msg.message_id, user_id)
            except Exception as ex:
                logging.error(f"自愈补发失败: {ex}")
        else:
            # 【降级防线】如果是因为引用的历史消息被删导致报错，直接剥离引用重发
            try:
                copied_msg = await bot.copy_message(
                    chat_id=GROUP_ID,
                    from_chat_id=message.chat.id,
                    message_id=message.message_id,
                    message_thread_id=topic_id
                )
                save_msg_mapping(message.message_id, copied_msg.message_id, user_id)
            except Exception as ex2:
                logging.error(f"剥离引用补发依然失败: {ex2}")


# 私聊消息编辑同步
@dp.edited_message(F.chat.type == "private")
async def handle_private_edit(message: types.Message):
    topic_msg_id = get_topic_msg_id(message.message_id)
    if not topic_msg_id:
        return
    try:
        if message.text:
            await bot.edit_message_text(text=message.text, chat_id=GROUP_ID, message_id=topic_msg_id)
        elif message.caption:
            await bot.edit_message_caption(caption=message.caption, chat_id=GROUP_ID, message_id=topic_msg_id)
    except TelegramBadRequest:
        pass

    # ================= 逻辑 2：处理群组话题消息 =================


@dp.message(F.chat.id == GROUP_ID)
async def handle_group_message(message: types.Message):
    topic_id = message.message_thread_id
    if not topic_id:
        return

    target_user_id = get_user_by_topic(topic_id)
    if not target_user_id:
        return

    # 管理员指令处理
    if message.text:
        cmd = message.text.split()[0]
        if cmd == "/info":
            try:
                # 动态探针：永远拉取最新的电报全网资料
                chat_info = await bot.get_chat(target_user_id)
                safe_full_name = html.escape(chat_info.full_name or "Unknown")
                username_str = f"@{chat_info.username}" if chat_info.username else "无"

                info_text = (f"👤 动态昵称：{safe_full_name}\n"
                             f"🆔 固定 ID：<code>{target_user_id}</code>\n"
                             f"🔗 当前用户名：{username_str}")
                await message.reply(info_text, parse_mode="HTML")
            except Exception as e:
                await message.reply(f"⚠️ 无法获取最新状态，对方可能已注销。\n固定 ID: <code>{target_user_id}</code>",
                                    parse_mode="HTML")
            return

        elif cmd == "/ban":
            set_ban_status(target_user_id, 1)
            await message.reply("🚫 该用户已被静音。")
            return
        elif cmd == "/unban":
            set_ban_status(target_user_id, 0)
            await message.reply("✅ 该用户已解除静音。")
            return

    if message.forum_topic_created or message.pinned_message:
        return

    try:
        reply_to = None
        if message.reply_to_message:
            user_msg_data = get_user_msg_id(message.reply_to_message.message_id)
            if user_msg_data:
                reply_to = user_msg_data[0]

        sent_msg = await bot.copy_message(
            chat_id=target_user_id,
            from_chat_id=GROUP_ID,
            message_id=message.message_id,
            reply_to_message_id=reply_to
        )
        save_msg_mapping(sent_msg.message_id, message.message_id, target_user_id)
    except Exception as e:
        await message.reply(f"⚠️ 发送失败，用户可能屏蔽了机器人。\n错误: {e}")


# 话题内消息编辑同步
@dp.edited_message(F.chat.id == GROUP_ID)
async def handle_group_edit(message: types.Message):
    user_msg_data = get_user_msg_id(message.message_id)
    if not user_msg_data:
        return

    user_msg_id, target_user_id = user_msg_data
    try:
        if message.text:
            await bot.edit_message_text(text=message.text, chat_id=target_user_id, message_id=user_msg_id)
        elif message.caption:
            await bot.edit_message_caption(caption=message.caption, chat_id=target_user_id, message_id=user_msg_id)
    except TelegramBadRequest:
        pass


async def main():
    init_db()
    logging.info("守护版机器人启动中...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())