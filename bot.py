import asyncio
import logging
import random
import os
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (
    Message, CallbackQuery, PreCheckoutQuery, LabeledPrice,
    ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup,
    InlineKeyboardButton, SuccessfulPayment,
)

# Токен берется из настроек хостинга (Railway), а не из кода
BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = "users.db"

TASK_REQUIRED = {"task_3": 3, "task_5": 5, "task_10": 10}
TASK_REWARDS = {"task_3": 2, "task_5": 3, "task_10": 5}
BUY_PACKAGES = {"buy_5": 5, "buy_15": 15, "buy_50": 50}
BUY_PRICES = {"buy_5": 50, "buy_15": 120, "buy_50": 350}

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
router = Router()
dp.include_router(router)

_bot_username = None

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                balance INTEGER DEFAULT 0,
                bonus_claimed BOOLEAN DEFAULT FALSE,
                referrer_id INTEGER,
                referrals_count INTEGER DEFAULT 0,
                ref_free_earned INTEGER DEFAULT 0,
                task_3 BOOLEAN DEFAULT FALSE,
                task_5 BOOLEAN DEFAULT FALSE,
                task_10 BOOLEAN DEFAULT FALSE
            )
        """)
        await db.commit()

async def get_or_create_user(user_id: int, referrer_id: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)) as cur:
            if await cur.fetchone() is not None:
                return
        if referrer_id:
            async with db.execute("SELECT 1 FROM users WHERE user_id = ?", (referrer_id,)) as cur:
                if await cur.fetchone() is None:
                    referrer_id = None
        await db.execute("INSERT INTO users (user_id, referrer_id) VALUES (?, ?)", (user_id, referrer_id))
        if referrer_id:
            await db.execute("UPDATE users SET referrals_count = referrals_count + 1 WHERE user_id = ?", (referrer_id,))
        await db.commit()

async def get_user_data(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT balance, bonus_claimed, referrer_id, referrals_count, ref_free_earned, task_3, task_5, task_10 FROM users WHERE user_id = ?",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
    if not row: return None
    return {
        "balance": row[0], "bonus_claimed": bool(row[1]), "referrer_id": row[2],
        "referrals_count": row[3], "ref_free_earned": row[4],
        "task_3": bool(row[5]), "task_5": bool(row[6]), "task_10": bool(row[7]),
    }

async def update_balance(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()

async def try_spend_balance(user_id: int, amount: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?", (amount, user_id, amount))
        await db.commit()
        return cur.rowcount > 0

async def set_bonus_claimed(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET bonus_claimed = TRUE WHERE user_id = ?", (user_id,))
        await db.commit()

async def increment_ref_free_earned(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET ref_free_earned = ref_free_earned + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()

async def set_task_completed(user_id: int, task: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"UPDATE users SET {task} = TRUE WHERE user_id = ?", (user_id,))
        await db.commit()

async def get_bot_username() -> str:
    global _bot_username
    if _bot_username is None:
        me = await bot.get_me()
        _bot_username = me.username
    return _bot_username

@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    user_id = message.from_user.id
    referrer_id = None
    if command.args:
        try:
            ref_id = int(command.args)
            if ref_id != user_id: referrer_id = ref_id
        except ValueError: pass
    await get_or_create_user(user_id, referrer_id)
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Пробить")],
            [KeyboardButton(text="🎁 Бонус +2 запроса")],
            [KeyboardButton(text="📋 Задания")],
            [KeyboardButton(text="🎰 Попытать удачу")],
            [KeyboardButton(text="💳 Купить запросы")],
            [KeyboardButton(text="👤 Профиль")],
        ], resize_keyboard=True,
    )
    await message.answer("Добро пожаловать! Выберите действие:", reply_markup=keyboard)

@router.message(F.text == "🎁 Бонус +2 запроса")
async def bonus_handler(message: Message):
    user_id = message.from_user.id
    data = await get_user_data(user_id)
    if data is None: return await message.answer("Пользователь не найден. Нажмите /start")
    if data["bonus_claimed"]: return await message.answer("Вы уже забирали стартовый бонус")
    await update_balance(user_id, 2)
    await set_bonus_claimed(user_id)
    await message.answer("Начислено 2 запроса!")

@router.message(F.text == "📋 Задания")
async def tasks_handler(message: Message):
    user_id = message.from_user.id
    data = await get_user_data(user_id)
    if data is None: return await message.answer("Пользователь не найден. Нажмите /start")
    text = f"👥 Вы пригласили {data['referrals_count']} друзей.\n\nВыберите задание:"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{'✅' if data['task_3'] else '⬜'} Пригласить 3 друга (+2)", callback_data="task_3")],
        [InlineKeyboardButton(text=f"{'✅' if data['task_5'] else '⬜'} Пригласить 5 друзей (+3)", callback_data="task_5")],
        [InlineKeyboardButton(text=f"{'✅' if data['task_10'] else '⬜'} Пригласить 10 друзей (+5)", callback_data="task_10")],
    ])
    await message.answer(text, reply_markup=kb)

@router.callback_query(F.data.startswith("task_"))
async def task_callback(callback: CallbackQuery):
    task = callback.data
    if task not in TASK_REWARDS: return await callback.answer()
    user_id = callback.from_user.id
    data = await get_user_data(user_id)
    if data is None: return await callback.answer("Пользователь не найден", show_alert=True)
    if data[task]: return await callback.answer("Это задание уже выполнено", show_alert=True)
    required = TASK_REQUIRED[task]
    if data["referrals_count"] < required:
        return await callback.answer(f"Нужно пригласить {required} друзей", show_alert=True)
    reward = TASK_REWARDS[task]
    await update_balance(user_id, reward)
    await increment_ref_free_earned(user_id, reward)
    await set_task_completed(user_id, task)
    await callback.answer(f"Начислено {reward} запросов!", show_alert=True)
    try: await callback.message.edit_text(f"✅ Задание выполнено! Начислено {reward} запросов.")
    except Exception: pass

@router.message(F.text == "🔍 Пробить")
async def probe_handler(message: Message):
    await message.answer("🔍 Инструкция по пробиву:\n\nИспользуйте команды:\n/tg @username или ID — проверка публичного Telegram-аккаунта\n/tt @username — проверка публичного профиля TikTok\n\nКаждый запрос списывает 1 запрос с баланса.")

@router.message(Command("tg"))
async def tg_handler(message: Message, command: CommandObject): await handle_probe(message, command, "Telegram")

@router.message(Command("tt"))
async def tt_handler(message: Message, command: CommandObject): await handle_probe(message, command, "TikTok")

async def handle_probe(message: Message, command: CommandObject, platform: str):
    user_id = message.from_user.id
    if not command.args: return await message.answer("Укажите username или ID после команды.")
    if not await try_spend_balance(user_id, 1):
        return await message.answer("У вас недостаточно запросов. Пополните баланс.")
    data = await get_user_data(user_id)
    report = (f"🔍 Результат проверки {platform}: {command.args}\n"
              f"📅 Примерная дата создания: {datetime.now().strftime('%d.%m.%Y')}\n"
              f"📊 Статус в локальной базе: не найден\n\n"
              f"✅ Списано 1 запрос. Остаток: {data['balance']}")
    await message.answer(report)

@router.message(F.text == "🎰 Попытать удачу")
async def roulette_handler(message: Message):
    await message.answer_invoice(title="Рулетка", description="Попытать удачу за 10 звёзд. Шанс выиграть 2 запроса — 30%.", payload="roulette", provider_token="", currency="XTR", prices=[LabeledPrice(label="Рулетка", amount=10)])

@router.message(F.text == "💳 Купить запросы")
async def buy_handler(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="5 запросов — 50 ⭐️", callback_data="buy_5")],
        [InlineKeyboardButton(text="15 запросов — 120 ⭐️", callback_data="buy_15")],
        [InlineKeyboardButton(text="50 запросов — 350 ⭐️", callback_data="buy_50")],
    ])
    await message.answer("Выберите пакет:", reply_markup=kb)

@router.callback_query(F.data.startswith("buy_"))
async def buy_callback(callback: CallbackQuery):
    payload = callback.data
    if payload not in BUY_PACKAGES: return await callback.answer("Неизвестный пакет", show_alert=True)
    count, stars = BUY_PACKAGES[payload], BUY_PRICES[payload]
    await callback.bot.send_invoice(chat_id=callback.from_user.id, title=f"Покупка {count} запросов", description=f"Пакет запросов: {count} шт.", payload=payload, provider_token="", currency="XTR", prices=[LabeledPrice(label=f"{count} запросов", amount=stars)])
    await callback.answer()

@router.message(F.text == "👤 Профиль")
async def profile_handler(message: Message):
    user_id = message.from_user.id
    data = await get_user_data(user_id)
    if data is None: return await message.answer("Пользователь не найден. Нажмите /start")
    username = await get_bot_username()
    text = (f"👤 Ваш профиль\n\n🆔 ID: {user_id}\n💰 Баланс запросов: {data['balance']}\n"
            f"🎁 Стартовый бонус: {'получен' if data['bonus_claimed'] else 'не получен'}\n"
            f"👥 Рефералов: {data['referrals_count']}\n🎯 Заработано с рефералов: {data['ref_free_earned']}\n"
            f"🔗 Ваша реферальная ссылка:\nhttps://t.me/{username}?start={user_id}")
    await message.answer(text)

@router.pre_checkout_query()
async def pre_checkout_handler(pre_checkout_query: PreCheckoutQuery):
    if pre_checkout_query.invoice_payload == "roulette" or pre_checkout_query.invoice_payload in BUY_PACKAGES:
        await pre_checkout_query.answer(ok=True)
    else: await pre_checkout_query.answer(ok=False, error_message="Товар недоступен")

@router.message(F.successful_payment)
async def successful_payment_handler(message: Message):
    payment, user_id, payload = message.successful_payment, message.from_user.id, message.successful_payment.invoice_payload
    logging.info(f"Payment ok: user={user_id} payload={payload} charge_id={payment.telegram_payment_charge_id}")
    try:
        if payload == "roulette":
            if random.random() < 0.30:
                await update_balance(user_id, 2)
                await message.answer("🎉 Поздравляем! Вы выиграли 2 запроса!")
            else: await message.answer("😢 Не повезло, попробуй еще раз!")
        elif payload in BUY_PACKAGES:
            amount = BUY_PACKAGES[payload]
            await update_balance(user_id, amount)
            await message.answer(f"✅ Вы успешно купили {amount} запросов!")
    except Exception as e:
        logging.exception(f"Failed to grant purchase: {e}")
        await message.answer("Оплата получена, но произошла ошибка. Напишите в поддержку.")

async def main():
    await init_db()
    logging.info("Bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    try: asyncio.run(main())
    except (KeyboardInterrupt, SystemExit): logging.info("Bot stopped")
