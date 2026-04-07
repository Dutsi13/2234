import asyncio
import sqlite3
import os
import time
import logging
import sys
import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import LabeledPrice  # Исправлено
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, RPCError

# Исправленный импорт для aiocryptopay (поддержка разных версий)
try:
    from aiocryptopay import AioCryptoPay
except ImportError:
    try:
        from aiocryptopay.api import AioCryptoPay
    except ImportError:
        AioCryptoPay = None

# --- НАСТРОЙКА ЛОГИРОВАНИЯ ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', stream=sys.stdout)
logger = logging.getLogger(__name__)

# --- КОНФИГУРАЦИЯ ---
API_TOKEN = '8648072212:AAE-hC9VtVpHpAgdY3tgj8GNNEucu1QfRXc'
API_ID = 20652575
API_HASH = 'c0d5c94ec3c668444dca9525940d876d'
ADMIN_ID = 7785932103
CRYPTO_PAY_TOKEN = 'ВАШ_ТОКЕН_ИЗ_@CryptoBot'  # Замените на ваш!

bot = Bot(token=API_TOKEN)
dp = Dispatcher()
crypto = AioCryptoPay(token=CRYPTO_PAY_TOKEN, testnet=True) if AioCryptoPay else None

# --- БАЗА ДАННЫХ ---
db = sqlite3.connect('bot_data.db', check_same_thread=False)
cur = db.cursor()


def init_db():
    cur.execute('''CREATE TABLE IF NOT EXISTS accounts 
                   (phone TEXT PRIMARY KEY, owner_id INTEGER, expires INTEGER, 
                    text TEXT DEFAULT 'Привет!', photo_id TEXT, 
                    interval INTEGER DEFAULT 5, chats TEXT DEFAULT '',
                    is_running INTEGER DEFAULT 0, price_per_min INTEGER DEFAULT 10)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS users 
                   (user_id INTEGER PRIMARY KEY, balance INTEGER DEFAULT 0)''')
    db.commit()


init_db()


class States(StatesGroup):
    waiting_for_phone = State()
    waiting_for_code = State()
    waiting_for_password = State()
    waiting_for_rent_time = State()
    edit_text = State()
    edit_interval = State()
    edit_chats = State()
    add_photo = State()
    top_up_amount = State()


def main_menu():
    kb = ReplyKeyboardBuilder()
    kb.button(text="📂 Каталог аккаунтов")
    kb.button(text="🔑 Моя аренда")
    kb.button(text="💰 Баланс")
    return kb.as_markup(resize_keyboard=True)


# --- УТИЛИТЫ ---
def get_balance(user_id):
    cur.execute('INSERT OR IGNORE INTO users (user_id) VALUES (?)', (user_id,))
    cur.execute('SELECT balance FROM users WHERE user_id = ?', (user_id,))
    res = cur.fetchone()
    return res[0] if res else 0


def add_balance(user_id, amount):
    cur.execute('UPDATE users SET balance = balance + ? WHERE user_id = ?', (amount, user_id))
    db.commit()


# --- КОМАНДЫ ---
@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    await message.answer("🤖 Бот запущен. Управляйте арендой через меню.", reply_markup=main_menu())


@dp.message(Command("givebal"))
async def adm_give(message: types.Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        args = command.args.split()
        add_balance(int(args[0]), int(args[1]))
        await message.answer(f"✅ Пользователю {args[0]} начислено {args[1]} руб.")
    except:
        await message.answer("Ошибка. Пример: /givebal ID СУММА")


@dp.message(Command("addacc"))
async def add_acc_start(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID: return
    await message.answer("Введите номер телефона (+7...):")
    await state.set_state(States.waiting_for_phone)


@dp.message(States.waiting_for_phone)
async def process_phone(message: types.Message, state: FSMContext):
    phone = message.text.strip().replace(" ", "")
    client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
    await client.connect()
    try:
        sent_code = await client.send_code_request(phone)
        await state.update_data(phone=phone, hash=sent_code.phone_code_hash)
        await message.answer("📩 Код из TG:")
        await state.set_state(States.waiting_for_code)
    except Exception as e:
        await message.answer(f"Ошибка: {e}")
    finally:
        await client.disconnect()


@dp.message(States.waiting_for_code)
async def process_code(message: types.Message, state: FSMContext):
    data = await state.get_data()
    client = TelegramClient(f"sessions/{data['phone']}", API_ID, API_HASH)
    await client.connect()
    try:
        await client.sign_in(data['phone'], message.text.strip(), phone_code_hash=data['hash'])
        cur.execute('INSERT OR REPLACE INTO accounts (phone, is_running, price_per_min) VALUES (?, 0, 10)',
                    (data['phone'],))
        db.commit()
        await message.answer("✅ Аккаунт добавлен.")
        await state.clear()
    except SessionPasswordNeededError:
        await message.answer("🔐 Введите 2FA пароль:")
        await state.set_state(States.waiting_for_password)
    finally:
        await client.disconnect()


@dp.message(States.waiting_for_password)
async def process_2fa(message: types.Message, state: FSMContext):
    data = await state.get_data()
    client = TelegramClient(f"sessions/{data['phone']}", API_ID, API_HASH)
    await client.connect()
    try:
        await client.sign_in(password=message.text.strip())
        cur.execute('INSERT OR REPLACE INTO accounts (phone, is_running, price_per_min) VALUES (?, 0, 10)',
                    (data['phone'],))
        db.commit()
        await message.answer("✅ Аккаунт добавлен (2FA).")
        await state.clear()
    except Exception as e:
        await message.answer(f"Ошибка: {e}")
    finally:
        await client.disconnect()


# --- ПЛАТЕЖИ ---
@dp.message(F.text == "💰 Баланс")
async def bal_menu(message: types.Message):
    bal = get_balance(message.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="💎 Stars", callback_data="topup_stars")
    kb.button(text="🔌 CryptoPay", callback_data="topup_crypto")
    await message.answer(f"💳 Ваш баланс: **{bal} руб.**", reply_markup=kb.as_markup(), parse_mode="Markdown")


@dp.callback_query(F.data.startswith("topup_"))
async def topup_init(call: types.CallbackQuery, state: FSMContext):
    await state.update_data(method=call.data.split("_")[1])
    await call.message.answer("Введите сумму пополнения (руб):")
    await state.set_state(States.top_up_amount)


@dp.message(States.top_up_amount)
async def create_pay(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return
    amount = int(message.text)
    data = await state.get_data()
    if data['method'] == 'stars':
        await message.answer_invoice(title="Пополнение", description="Баланс", payload=f"st_{amount}",
                                     currency="XTR", prices=[LabeledPrice(label="XTR", amount=max(1, amount // 2))])
    elif crypto:
        inv = await crypto.create_invoice(asset='USDT', amount=round(amount / 100, 2))
        kb = InlineKeyboardBuilder()
        kb.button(text="Оплатить", url=inv.bot_invoice_url)
        kb.button(text="Проверить", callback_data=f"check_{inv.invoice_id}_{amount}")
        await message.answer("Оплатите через CryptoBot:", reply_markup=kb.as_markup())
    await state.clear()


@dp.callback_query(F.data.startswith("check_"))
async def check_pay(call: types.CallbackQuery):
    _, inv_id, amount = call.data.split("_")
    invoices = await crypto.get_invoices(invoice_ids=int(inv_id))
    if invoices and invoices.status == 'paid':
        add_balance(call.from_user.id, int(amount))
        await call.message.edit_text(f"✅ Зачислено {amount} руб.")
    else:
        await call.answer("❌ Не оплачено", show_alert=True)


@dp.pre_checkout_query()
async def pre_checkout(query: types.PreCheckoutQuery):
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def success_pay(message: types.Message):
    amount = int(message.successful_payment.invoice_payload.split("_")[1])
    add_balance(message.from_user.id, amount)
    await message.answer(f"✅ Баланс пополнен!")


# --- КАТАЛОГ ---
@dp.message(F.text == "📂 Каталог аккаунтов")
async def catalog(message: types.Message):
    now = int(time.time())
    cur.execute('SELECT phone, price_per_min FROM accounts WHERE owner_id IS NULL OR expires < ?', (now,))
    rows = cur.fetchall()
    if not rows: return await message.answer("📭 Аккаунтов нет.")
    kb = InlineKeyboardBuilder()
    for r in rows: kb.button(text=f"📱 {r[0]} ({r[1]}₽/мин)", callback_data=f"rent_{r[0]}")
    kb.adjust(1)
    await message.answer("Выберите аккаунт:", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("rent_"))
async def rent_start(call: types.CallbackQuery, state: FSMContext):
    p = call.data.split("_")[1]
    cur.execute('SELECT price_per_min FROM accounts WHERE phone = ?', (p,))
    price = cur.fetchone()[0]
    await state.update_data(rp=p, rpr=price)
    await call.message.answer(f"Аккаунт: {p}. Сколько минут аренды?")
    await state.set_state(States.waiting_for_rent_time)


@dp.message(States.waiting_for_rent_time)
async def rent_finish(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return
    mins = int(message.text)
    data = await state.get_data()
    cost = mins * data['rpr']
    if get_balance(message.from_user.id) < cost:
        return await message.answer(f"❌ Нужно {cost} руб.")
    add_balance(message.from_user.id, -cost)
    exp = int(time.time()) + (mins * 60)
    cur.execute('UPDATE accounts SET owner_id = ?, expires = ?, is_running = 0 WHERE phone = ?',
                (message.from_user.id, exp, data['rp']))
    db.commit()
    await message.answer("✅ Арендовано!", reply_markup=main_menu())
    await state.clear()


# --- УПРАВЛЕНИЕ ---
@dp.message(F.text == "🔑 Моя аренда")
async def my_rent(message: types.Message):
    now = int(time.time())
    cur.execute('SELECT phone FROM accounts WHERE owner_id = ? AND expires > ?', (message.from_user.id, now))
    rows = cur.fetchall()
    if not rows: return await message.answer("У вас нет активных аренд.")
    kb = InlineKeyboardBuilder()
    for (p,) in rows: kb.button(text=f"⚙️ {p}", callback_data=f"manage_{p}")
    kb.adjust(1)
    await message.answer("Ваши аренды:", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("manage_"))
async def manage(call: types.CallbackQuery):
    p = call.data.replace("manage_", "")
    cur.execute('SELECT is_running, interval FROM accounts WHERE phone = ?', (p,))
    res = cur.fetchone()
    status = "🟢 ВКЛ" if res[0] else "⚪️ ВЫКЛ"
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Текст", callback_data=f"edit_text_{p}")
    kb.button(text="👥 Чаты", callback_data=f"edit_chats_{p}")
    kb.button(text="🛑 СТОП" if res[0] else "🚀 ПУСК", callback_data=f"{'stop' if res[0] else 'run'}_{p}")
    kb.adjust(2, 1)
    await call.message.edit_text(f"📱 {p}\nСтатус: {status}\nИнт: {res[1]} сек.", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("run_"))
async def run_acc(call: types.CallbackQuery):
    p = call.data.replace("run_", "")
    cur.execute('UPDATE accounts SET is_running = 1 WHERE phone = ?', (p,))
    db.commit()
    asyncio.create_task(broadcast_loop(p, call.from_user.id))
    await manage(call)


@dp.callback_query(F.data.startswith("stop_"))
async def stop_acc(call: types.CallbackQuery):
    p = call.data.replace("stop_", "")
    cur.execute('UPDATE accounts SET is_running = 0 WHERE phone = ?', (p,))
    db.commit()
    await manage(call)


# --- РАССЫЛКА ---
async def broadcast_loop(phone, user_id):
    client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
    try:
        await client.connect()
        while True:
            cur.execute('SELECT is_running, text, interval, chats, expires FROM accounts WHERE phone = ?', (phone,))
            res = cur.fetchone()
            if not res or not res[0] or int(time.time()) > res[4]:
                cur.execute('UPDATE accounts SET is_running = 0 WHERE phone = ?', (phone,))
                db.commit()
                break

            chats = [c.strip() for c in res[3].replace('\n', ',').split(',') if c.strip()]
            for chat in chats:
                cur.execute('SELECT is_running FROM accounts WHERE phone = ?', (phone,))
                if not cur.fetchone()[0]: break
                try:
                    await client.send_message(chat, res[1])
                except Exception as e:
                    logger.error(f"Err {chat}: {e}")
                await asyncio.sleep(res[2])
            await asyncio.sleep(5)
    finally:
        await client.disconnect()


async def main():
    if not os.path.exists('sessions'): os.makedirs('sessions')
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())import asyncio
import sqlite3
import os
import time
import logging
import sys
import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import LabeledPrice  # Исправлено
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, RPCError

# Исправленный импорт для aiocryptopay (поддержка разных версий)
try:
    from aiocryptopay import AioCryptoPay
except ImportError:
    try:
        from aiocryptopay.api import AioCryptoPay
    except ImportError:
        AioCryptoPay = None

# --- НАСТРОЙКА ЛОГИРОВАНИЯ ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', stream=sys.stdout)
logger = logging.getLogger(__name__)

# --- КОНФИГУРАЦИЯ ---
API_TOKEN = '8648072212:AAE-hC9VtVpHpAgdY3tgj8GNNEucu1QfRXc'
API_ID = 20652575
API_HASH = 'c0d5c94ec3c668444dca9525940d876d'
ADMIN_ID = 7785932103
CRYPTO_PAY_TOKEN = 'ВАШ_ТОКЕН_ИЗ_@CryptoBot' # Замените на ваш!

bot = Bot(token=API_TOKEN)
dp = Dispatcher()
crypto = AioCryptoPay(token=CRYPTO_PAY_TOKEN, testnet=True) if AioCryptoPay else None

# --- БАЗА ДАННЫХ ---
db = sqlite3.connect('bot_data.db', check_same_thread=False)
cur = db.cursor()

def init_db():
    cur.execute('''CREATE TABLE IF NOT EXISTS accounts 
                   (phone TEXT PRIMARY KEY, owner_id INTEGER, expires INTEGER, 
                    text TEXT DEFAULT 'Привет!', photo_id TEXT, 
                    interval INTEGER DEFAULT 5, chats TEXT DEFAULT '',
                    is_running INTEGER DEFAULT 0, price_per_min INTEGER DEFAULT 10)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS users 
                   (user_id INTEGER PRIMARY KEY, balance INTEGER DEFAULT 0)''')
    db.commit()

init_db()

class States(StatesGroup):
    waiting_for_phone = State()
    waiting_for_code = State()
    waiting_for_password = State()
    waiting_for_rent_time = State()
    edit_text = State()
    edit_interval = State()
    edit_chats = State()
    add_photo = State()
    top_up_amount = State()

def main_menu():
    kb = ReplyKeyboardBuilder()
    kb.button(text="📂 Каталог аккаунтов")
    kb.button(text="🔑 Моя аренда")
    kb.button(text="💰 Баланс")
    return kb.as_markup(resize_keyboard=True)

# --- УТИЛИТЫ ---
def get_balance(user_id):
    cur.execute('INSERT OR IGNORE INTO users (user_id) VALUES (?)', (user_id,))
    cur.execute('SELECT balance FROM users WHERE user_id = ?', (user_id,))
    res = cur.fetchone()
    return res[0] if res else 0

def add_balance(user_id, amount):
    cur.execute('UPDATE users SET balance = balance + ? WHERE user_id = ?', (amount, user_id))
    db.commit()

# --- КОМАНДЫ ---
@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    await message.answer("🤖 Бот запущен. Управляйте арендой через меню.", reply_markup=main_menu())

@dp.message(Command("givebal"))
async def adm_give(message: types.Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        args = command.args.split()
        add_balance(int(args[0]), int(args[1]))
        await message.answer(f"✅ Пользователю {args[0]} начислено {args[1]} руб.")
    except: await message.answer("Ошибка. Пример: /givebal ID СУММА")

@dp.message(Command("addacc"))
async def add_acc_start(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID: return
    await message.answer("Введите номер телефона (+7...):")
    await state.set_state(States.waiting_for_phone)

@dp.message(States.waiting_for_phone)
async def process_phone(message: types.Message, state: FSMContext):
    phone = message.text.strip().replace(" ", "")
    client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
    await client.connect()
    try:
        sent_code = await client.send_code_request(phone)
        await state.update_data(phone=phone, hash=sent_code.phone_code_hash)
        await message.answer("📩 Код из TG:")
        await state.set_state(States.waiting_for_code)
    except Exception as e:
        await message.answer(f"Ошибка: {e}")
    finally: await client.disconnect()

@dp.message(States.waiting_for_code)
async def process_code(message: types.Message, state: FSMContext):
    data = await state.get_data()
    client = TelegramClient(f"sessions/{data['phone']}", API_ID, API_HASH)
    await client.connect()
    try:
        await client.sign_in(data['phone'], message.text.strip(), phone_code_hash=data['hash'])
        cur.execute('INSERT OR REPLACE INTO accounts (phone, is_running, price_per_min) VALUES (?, 0, 10)', (data['phone'],))
        db.commit()
        await message.answer("✅ Аккаунт добавлен.")
        await state.clear()
    except SessionPasswordNeededError:
        await message.answer("🔐 Введите 2FA пароль:")
        await state.set_state(States.waiting_for_password)
    finally: await client.disconnect()

@dp.message(States.waiting_for_password)
async def process_2fa(message: types.Message, state: FSMContext):
    data = await state.get_data()
    client = TelegramClient(f"sessions/{data['phone']}", API_ID, API_HASH)
    await client.connect()
    try:
        await client.sign_in(password=message.text.strip())
        cur.execute('INSERT OR REPLACE INTO accounts (phone, is_running, price_per_min) VALUES (?, 0, 10)', (data['phone'],))
        db.commit()
        await message.answer("✅ Аккаунт добавлен (2FA).")
        await state.clear()
    except Exception as e: await message.answer(f"Ошибка: {e}")
    finally: await client.disconnect()

# --- ПЛАТЕЖИ ---
@dp.message(F.text == "💰 Баланс")
async def bal_menu(message: types.Message):
    bal = get_balance(message.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="💎 Stars", callback_data="topup_stars")
    kb.button(text="🔌 CryptoPay", callback_data="topup_crypto")
    await message.answer(f"💳 Ваш баланс: **{bal} руб.**", reply_markup=kb.as_markup(), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("topup_"))
async def topup_init(call: types.CallbackQuery, state: FSMContext):
    await state.update_data(method=call.data.split("_")[1])
    await call.message.answer("Введите сумму пополнения (руб):")
    await state.set_state(States.top_up_amount)

@dp.message(States.top_up_amount)
async def create_pay(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return
    amount = int(message.text)
    data = await state.get_data()
    if data['method'] == 'stars':
        await message.answer_invoice(title="Пополнение", description="Баланс", payload=f"st_{amount}",
            currency="XTR", prices=[LabeledPrice(label="XTR", amount=max(1, amount // 2))])
    elif crypto:
        inv = await crypto.create_invoice(asset='USDT', amount=round(amount/100, 2))
        kb = InlineKeyboardBuilder()
        kb.button(text="Оплатить", url=inv.bot_invoice_url)
        kb.button(text="Проверить", callback_data=f"check_{inv.invoice_id}_{amount}")
        await message.answer("Оплатите через CryptoBot:", reply_markup=kb.as_markup())
    await state.clear()

@dp.callback_query(F.data.startswith("check_"))
async def check_pay(call: types.CallbackQuery):
    _, inv_id, amount = call.data.split("_")
    invoices = await crypto.get_invoices(invoice_ids=int(inv_id))
    if invoices and invoices.status == 'paid':
        add_balance(call.from_user.id, int(amount))
        await call.message.edit_text(f"✅ Зачислено {amount} руб.")
    else: await call.answer("❌ Не оплачено", show_alert=True)

@dp.pre_checkout_query()
async def pre_checkout(query: types.PreCheckoutQuery):
    await query.answer(ok=True)

@dp.message(F.successful_payment)
async def success_pay(message: types.Message):
    amount = int(message.successful_payment.invoice_payload.split("_")[1])
    add_balance(message.from_user.id, amount)
    await message.answer(f"✅ Баланс пополнен!")

# --- КАТАЛОГ ---
@dp.message(F.text == "📂 Каталог аккаунтов")
async def catalog(message: types.Message):
    now = int(time.time())
    cur.execute('SELECT phone, price_per_min FROM accounts WHERE owner_id IS NULL OR expires < ?', (now,))
    rows = cur.fetchall()
    if not rows: return await message.answer("📭 Аккаунтов нет.")
    kb = InlineKeyboardBuilder()
    for r in rows: kb.button(text=f"📱 {r[0]} ({r[1]}₽/мин)", callback_data=f"rent_{r[0]}")
    kb.adjust(1)
    await message.answer("Выберите аккаунт:", reply_markup=kb.as_markup())

@dp.callback_query(F.data.startswith("rent_"))
async def rent_start(call: types.CallbackQuery, state: FSMContext):
    p = call.data.split("_")[1]
    cur.execute('SELECT price_per_min FROM accounts WHERE phone = ?', (p,))
    price = cur.fetchone()[0]
    await state.update_data(rp=p, rpr=price)
    await call.message.answer(f"Аккаунт: {p}. Сколько минут аренды?")
    await state.set_state(States.waiting_for_rent_time)

@dp.message(States.waiting_for_rent_time)
async def rent_finish(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return
    mins = int(message.text)
    data = await state.get_data()
    cost = mins * data['rpr']
    if get_balance(message.from_user.id) < cost:
        return await message.answer(f"❌ Нужно {cost} руб.")
    add_balance(message.from_user.id, -cost)
    exp = int(time.time()) + (mins * 60)
    cur.execute('UPDATE accounts SET owner_id = ?, expires = ?, is_running = 0 WHERE phone = ?', (message.from_user.id, exp, data['rp']))
    db.commit()
    await message.answer("✅ Арендовано!", reply_markup=main_menu())
    await state.clear()

# --- УПРАВЛЕНИЕ ---
@dp.message(F.text == "🔑 Моя аренда")
async def my_rent(message: types.Message):
    now = int(time.time())
    cur.execute('SELECT phone FROM accounts WHERE owner_id = ? AND expires > ?', (message.from_user.id, now))
    rows = cur.fetchall()
    if not rows: return await message.answer("У вас нет активных аренд.")
    kb = InlineKeyboardBuilder()
    for (p,) in rows: kb.button(text=f"⚙️ {p}", callback_data=f"manage_{p}")
    kb.adjust(1)
    await message.answer("Ваши аренды:", reply_markup=kb.as_markup())

@dp.callback_query(F.data.startswith("manage_"))
async def manage(call: types.CallbackQuery):
    p = call.data.replace("manage_", "")
    cur.execute('SELECT is_running, interval FROM accounts WHERE phone = ?', (p,))
    res = cur.fetchone()
    status = "🟢 ВКЛ" if res[0] else "⚪️ ВЫКЛ"
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Текст", callback_data=f"edit_text_{p}")
    kb.button(text="👥 Чаты", callback_data=f"edit_chats_{p}")
    kb.button(text="🛑 СТОП" if res[0] else "🚀 ПУСК", callback_data=f"{'stop' if res[0] else 'run'}_{p}")
    kb.adjust(2, 1)
    await call.message.edit_text(f"📱 {p}\nСтатус: {status}\nИнт: {res[1]} сек.", reply_markup=kb.as_markup())

@dp.callback_query(F.data.startswith("run_"))
async def run_acc(call: types.CallbackQuery):
    p = call.data.replace("run_", "")
    cur.execute('UPDATE accounts SET is_running = 1 WHERE phone = ?', (p,))
    db.commit()
    asyncio.create_task(broadcast_loop(p, call.from_user.id))
    await manage(call)

@dp.callback_query(F.data.startswith("stop_"))
async def stop_acc(call: types.CallbackQuery):
    p = call.data.replace("stop_", "")
    cur.execute('UPDATE accounts SET is_running = 0 WHERE phone = ?', (p,))
    db.commit()
    await manage(call)

# --- РАССЫЛКА ---
async def broadcast_loop(phone, user_id):
    client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
    try:
        await client.connect()
        while True:
            cur.execute('SELECT is_running, text, interval, chats, expires FROM accounts WHERE phone = ?', (phone,))
            res = cur.fetchone()
            if not res or not res[0] or int(time.time()) > res[4]:
                cur.execute('UPDATE accounts SET is_running = 0 WHERE phone = ?', (phone,))
                db.commit()
                break

            chats = [c.strip() for c in res[3].replace('\n', ',').split(',') if c.strip()]
            for chat in chats:
                cur.execute('SELECT is_running FROM accounts WHERE phone = ?', (phone,))
                if not cur.fetchone()[0]: break
                try: await client.send_message(chat, res[1])
                except Exception as e: logger.error(f"Err {chat}: {e}")
                await asyncio.sleep(res[2])
            await asyncio.sleep(5)
    finally: await client.disconnect()

async def main():
    if not os.path.exists('sessions'): os.makedirs('sessions')
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())