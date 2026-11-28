import asyncio
import json
import logging

import aiohttp
from aiohttp import web

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

import config
import database
import texts
from products import PRODUCTS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("storefront")

router = Router()


class ProductCB(CallbackData, prefix="prod"):
    action: str
    product_id: str


class OrderForm(StatesGroup):
    waiting_params = State()


def main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🧾 Каталог")],
            [KeyboardButton(text="📦 Мои заказы")],
            [KeyboardButton(text="❓ Помощь")],
        ],
        resize_keyboard=True,
    )


def catalog_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for pid, product in PRODUCTS.items():
        builder.button(
            text=f"{product['title']} — {product['price_stars']} ⭐",
            callback_data=ProductCB(action="view", product_id=pid),
        )
    builder.adjust(1)
    return builder.as_markup()


def product_kb(product_id: str) -> InlineKeyboardMarkup:
    product = PRODUCTS[product_id]
    builder = InlineKeyboardBuilder()
    builder.button(
        text=f"Оплатить {product['price_stars']} ⭐",
        callback_data=ProductCB(action="pay", product_id=product_id),
    )
    builder.button(text="« Назад в каталог", callback_data=ProductCB(action="catalog", product_id=product_id))
    builder.adjust(1)
    return builder.as_markup()


def product_text(product_id: str) -> str:
    product = PRODUCTS[product_id]
    return (
        f"<b>{product['title']}</b>\n\n"
        f"{product['description']}\n\n"
        f"💰 Цена: <b>{product['price_stars']} ⭐</b>\n"
        f"⏱ Готовность: <b>{product['sla']}</b>\n"
        f"📄 До {product['max_limit']} строк в файле"
    )


def parse_params(product_id: str, raw: str) -> dict:
    raw = raw.strip()
    product = PRODUCTS[product_id]
    if product_id == "vk_groups":
        if not raw:
            raise ValueError("empty query")
        return {"query": raw, "limit": product["default_limit"]}
    if product_id == "wb_niche":
        if not raw:
            raise ValueError("empty query")
        return {"query": raw, "sort": "price_asc", "limit": product["default_limit"]}
    parts = [p.strip() for p in raw.split(",", 1)]
    if len(parts) != 2 or not all(parts):
        raise ValueError("expected 'city, query'")
    if product_id == "gis_places":
        return {"city": parts[0], "rubric": parts[1], "limit": product["default_limit"]}
    return {"city": parts[0], "query": parts[1], "days": 30, "limit": product["default_limit"]}


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    database.upsert_lead(message.from_user.id, source="chat_auto")
    await message.answer(texts.START, reply_markup=main_menu_kb())


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    if message.from_user.id != config.ADMIN_ID:
        return
    queue = database.queue_stats()
    lines = [f"{status}: {count}" for status, count in sorted(queue.items())]
    workers = []
    for hb in database.list_heartbeats():
        age = database.now() - hb["last_seen"]
        workers.append(f"• {hb['worker_id']} — {age // 60} мин назад (v{hb['version'] or '?'})")
    if not workers:
        workers = ["• пока никто не подключался"]
    await message.answer(
        texts.ADMIN_STATS.format(
            queue="\n".join(lines) or "пусто",
            workers="\n".join(workers),
            leads=database.count_leads(),
        )
    )


@router.message(F.text == "🧾 Каталог")
async def show_catalog(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(texts.CATALOG, reply_markup=catalog_kb())


@router.message(F.text == "❓ Помощь")
async def show_help(message: Message) -> None:
    await message.answer(texts.HELP)


@router.message(F.text == "📦 Мои заказы")
async def my_orders(message: Message) -> None:
    jobs = database.list_user_jobs(message.from_user.id)
    if not jobs:
        await message.answer(texts.MY_ORDERS_EMPTY)
        return
    lines = []
    for job in jobs:
        title = PRODUCTS.get(job["job_type"], {}).get("title", job["job_type"])
        status = texts.STATUS_LABELS.get(job["status"], job["status"])
        lines.append(f"#{job['id']} — {title}\n{status}")
    await message.answer(texts.ORDERS_HEADER + "\n\n".join(lines))


@router.callback_query(ProductCB.filter(F.action == "catalog"))
async def back_to_catalog(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text(texts.CATALOG, reply_markup=catalog_kb())
    await callback.answer()


@router.callback_query(ProductCB.filter(F.action == "view"))
async def view_product(callback: CallbackQuery, callback_data: ProductCB, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text(
        product_text(callback_data.product_id),
        reply_markup=product_kb(callback_data.product_id),
    )
    await callback.answer()


@router.callback_query(ProductCB.filter(F.action == "order"))
async def order_product(callback: CallbackQuery, callback_data: ProductCB, state: FSMContext) -> None:
    product = PRODUCTS[callback_data.product_id]
    await state.set_state(OrderForm.waiting_params)
    await state.update_data(product_id=callback_data.product_id, is_admin=False)
    await callback.message.edit_text(
        texts.PARAMS_ASK.format(title=product["title"], prompt=product["params_prompt"]),
        reply_markup=None,
    )
    await callback.answer()


# --- АДМИН-ПАТЧ (БЕСПЛАТНЫЕ ЗАКАЗЫ) ---

@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    if message.from_user.id != config.ADMIN_ID:
        await message.answer("⛔ У вас нет доступа.")
        return
    
    builder = InlineKeyboardBuilder()
    for pid, product in PRODUCTS.items():
        builder.button(
            text=f"[ADMIN] {product['title']}",
            callback_data=ProductCB(action="admin_order", product_id=pid),
        )
    builder.adjust(1)
    await message.answer(
        "🛠 <b>Админ-панель</b>\n\nВыбери продукт для теста (без оплаты):",
        reply_markup=builder.as_markup()
    )
    await state.clear()

@router.callback_query(ProductCB.filter(F.action == "admin_order"))
async def admin_order_product(callback: CallbackQuery, callback_data: ProductCB, state: FSMContext) -> None:
    if callback.from_user.id != config.ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return
    
    product = PRODUCTS[callback_data.product_id]
    await state.set_state(OrderForm.waiting_params)
    await state.update_data(product_id=callback_data.product_id, is_admin=True)
    await callback.message.edit_text(
        f"🛠 <b>[ADMIN] {product['title']}</b>\n\n{product['params_prompt']}",
        reply_markup=None,
    )
    await callback.answer()


@router.message(OrderForm.waiting_params)
async def receive_params(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    product_id = data.get("product_id")
    if not product_id or product_id not in PRODUCTS:
        await state.clear()
        await message.answer(texts.CATALOG, reply_markup=catalog_kb())
        return
    try:
        params = parse_params(product_id, message.text or "")
    except ValueError:
        product = PRODUCTS[product_id]
        await message.answer(texts.PARAMS_BAD.format(prompt=product["params_prompt"]))
        return
    await state.update_data(params=params)
    product = PRODUCTS[product_id]
    summary = ", ".join(f"{k}: {v}" for k, v in params.items() if k != "limit")

    data = await state.get_data()
    is_admin = data.get("is_admin", False)

    if is_admin:
        builder = InlineKeyboardBuilder()
        builder.button(
            text="🛠 Создать бесплатно",
            callback_data=ProductCB(action="admin_pay", product_id=product_id),
        )
        await message.answer(
            f"📝 <b>[ADMIN] Проверьте заказ</b>\n\n{product['title']}\n{summary}\n\n"
            f"⏱ {product['sla']}\n\n"
            f"Нажмите «Создать бесплатно».",
            reply_markup=builder.as_markup(),
        )
    else:
        await message.answer(
            f"📝 <b>Проверьте заказ</b>\n\n{product['title']}\n{summary}\n\n"
            f"💰 {product['price_stars']} ⭐ · ⏱ {product['sla']}\n\n"
            f"Нажмите «Оплатить» — счёт придёт следующим сообщением.",
            reply_markup=product_kb(product_id),
        )
    await state.set_state(None)


@router.callback_query(ProductCB.filter(F.action == "admin_pay"))
async def admin_pay_product(callback: CallbackQuery, callback_data: ProductCB, state: FSMContext, bot: Bot) -> None:
    if callback.from_user.id != config.ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return
    
    data = await state.get_data()
    product_id = callback_data.product_id
    params = data.get("params") or {}
    product = PRODUCTS.get(product_id)
    
    if not product:
        await callback.answer("Продукт не найден")
        return
    
    job = database.create_job(
        user_id=callback.from_user.id,
        job_type=product_id,
        params=params,
        price_stars=0,
        executor=product["executor"],
        charge_id="admin_test",
    )
    
    await state.clear()
    await callback.message.edit_text(f"✅ [ADMIN] Заказ #{job['id']} создан бесплатно!")
    
    if product["executor"] == "actions":
        await dispatch_actions_job(bot, job)
        await callback.message.answer(texts.ACTIONS_QUEUED)
    else:
        await callback.message.answer(texts.TERMUX_QUEUED)


@router.callback_query(ProductCB.filter(F.action == "pay"))
async def pay_product(callback: CallbackQuery, callback_data: ProductCB, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("product_id") != callback_data.product_id or not data.get("params"):
        product = PRODUCTS[callback_data.product_id]
        await state.set_state(OrderForm.waiting_params)
        await state.update_data(product_id=callback_data.product_id)
        await callback.message.answer(
            texts.PARAMS_ASK.format(title=product["title"], prompt=product["params_prompt"])
        )
        await callback.answer("Сначала пришлите параметры заказа")
        return
    product = PRODUCTS[callback_data.product_id]
    await callback.message.answer_invoice(
        title=product["title"],
        description=product["description"][:250],
        payload=f"{callback_data.product_id}:{callback.from_user.id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=product["title"], amount=product["price_stars"])],
    )
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    await query.answer(ok=True)


async def dispatch_actions_job(bot: Bot, job: dict) -> bool:
    if not config.GITHUB_REPO or not config.GITHUB_TOKEN:
        await alert_admin(bot, f"GITHUB_REPO/GITHUB_TOKEN не заданы — job #{job['id']} ждёт в очереди.")
        return False
    payload = {
        "job_id": job["id"],
        "user_id": job["user_id"],
        "job_type": job["job_type"],
        "params": json.loads(job["params"]),
        "file_label": job["file_label"],
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"https://api.github.com/repos/{config.GITHUB_REPO}/dispatches",
                json={"event_type": "parse_job", "client_payload": payload},
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {config.GITHUB_TOKEN}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status not in (200, 204):
                    raise RuntimeError(f"dispatch {resp.status}: {(await resp.text())[:200]}")
        return True
    except Exception as exc:
        log.error("dispatch failed for job %s: %s", job["id"], exc)
        await alert_admin(bot, f"Не удалось запустить Actions для job #{job['id']}: {exc}")
        return False


async def alert_admin(bot: Bot, text: str) -> None:
    if not config.ADMIN_ID:
        return
    try:
        await bot.send_message(config.ADMIN_ID, f"🚨 {text}")
    except Exception:
        log.exception("admin alert failed")


async def refund_job(bot: Bot, job: dict) -> bool:
    charge = job.get("telegram_payment_charge_id")
    if not charge or not job.get("price_stars"):
        return False
    try:
        await bot.refund_star_payment(
            user_id=job["user_id"], telegram_payment_charge_id=charge
        )
        return True
    except Exception as exc:
        log.error("refund failed for job %s: %s", job["id"], exc)
        await alert_admin(bot, f"Refund не прошёл для job #{job['id']}: {exc}. Сделать вручную!")
        return False


@router.message(F.successful_payment)
async def on_successful_payment(message: Message, state: FSMContext, bot: Bot) -> None:
    payment = message.successful_payment
    data = await state.get_data()
    product_id = data.get("product_id")
    params = data.get("params") or {}
    await state.clear()
    if not product_id:
        product_id = payment.invoice_payload.split(":", 1)[0]
    product = PRODUCTS.get(product_id)
    if not product:
        await alert_admin(bot, f"Оплата неизвестного продукта {product_id!r} от {message.from_user.id}")
        return
    job = database.create_job(
        user_id=message.from_user.id,
        job_type=product_id,
        params=params,
        price_stars=payment.total_amount,
        executor=product["executor"],
        charge_id=payment.telegram_payment_charge_id,
    )
    database.upsert_lead(message.from_user.id, stage="paid")
    await message.answer(texts.PAID.format(sla=product["sla"]))
    if product["executor"] == "actions":
        await dispatch_actions_job(bot, job)
        await message.answer(texts.ACTIONS_QUEUED)
    else:
        await message.answer(texts.TERMUX_QUEUED)
    await alert_admin(
        bot,
        f"💰 Новый заказ #{job['id']}: {product['title']} за {payment.total_amount} ⭐ "
        f"от {message.from_user.id} ({product['executor']})",
    )


def check_worker_token(request: web.Request) -> None:
    if request.headers.get("X-Worker-Token") != config.WORKER_TOKEN:
        log.warning("worker request with bad token from %s", request.remote)
        raise web.HTTPForbidden(text="forbidden")


async def worker_jobs(request: web.Request) -> web.Response:
    check_worker_token(request)
    executor = request.query.get("executor", "termux")
    worker_id = request.query.get("worker_id", "unknown")
    job = database.claim_job(executor=executor, worker_id=worker_id)
    if not job:
        return web.json_response({"job": None})
    log.info("job %s claimed by %s (%s)", job["id"], worker_id, executor)
    return web.json_response(
        {
            "job": {
                "id": job["id"],
                "user_id": job["user_id"],
                "job_type": job["job_type"],
                "params": json.loads(job["params"]),
                "file_label": job["file_label"],
            }
        }
    )


async def worker_done(request: web.Request) -> web.Response:
    check_worker_token(request)
    job_id = int(request.match_info["job_id"])
    if request.content_type.startswith("multipart/"):
        post = await request.post()
        summary = json.loads(str(post.get("summary") or "{}"))
    else:
        body = await request.json()
        summary = body.get("summary", body)
    job = database.finish_job(job_id)
    if not job:
        return web.json_response({"ok": False, "error": "job not found"}, status=404)
    log.info("job %s done: %s", job_id, summary)
    bot: Bot = request.app["bot"]
    try:
        await bot.send_message(
            job["user_id"], texts.DONE.format(file=(job["file_label"] or f"job_{job_id}") + ".xlsx")
        )
    except Exception:
        log.exception("done message failed for job %s", job_id)
    return web.json_response({"ok": True})


async def worker_error(request: web.Request) -> web.Response:
    check_worker_token(request)
    job_id = int(request.match_info["job_id"])
    data = await request.json()
    error_text = (
        f"{data.get('stage', '?')}/{data.get('code', 'unknown')}: {data.get('message', '')}"
    )
    job = database.report_error(job_id, error_text)
    if not job:
        return web.json_response({"ok": False, "error": "job not found"}, status=404)
    bot: Bot = request.app["bot"]
    if job["status"] == "failed":
        refunded = await refund_job(bot, job)
        try:
            await bot.send_message(job["user_id"], texts.DELAY)
        except Exception:
            log.exception("delay message failed for job %s", job_id)
        await alert_admin(
            bot,
            f"Job #{job_id} провалился окончательно: {error_text}. "
            + ("Stars возвращены." if refunded else "Проверьте возврат Stars вручную."),
        )
    else:
        log.info("job %s requeued: %s", job_id, error_text)
        if data.get("code") == "source_blocked":
            await alert_admin(bot, f"Источник заблокировал воркер (job #{job_id}): {error_text}")
    return web.json_response({"ok": True, "status": job["status"]})


async def worker_heartbeat(request: web.Request) -> web.Response:
    check_worker_token(request)
    data = await request.json()
    database.upsert_heartbeat(
        data.get("worker_id", "unknown"), str(data.get("version", ""))
    )
    return web.json_response({"ok": True})


def fmt_duration(seconds: int) -> str:
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} мин"
    return f"{minutes // 60} ч {minutes % 60} мин"


_alerted_workers: set[str] = set()
_alerted_stale_new: set[int] = set()


async def monitoring_cycle(bot: Bot) -> None:
    queue = database.queue_stats()
    pending = queue.get("new", 0) + queue.get("in_progress", 0)

    for hb in database.stale_heartbeats(config.HEARTBEAT_STALE_MIN * 60):
        if hb["worker_id"] not in _alerted_workers:
            _alerted_workers.add(hb["worker_id"])
            if database.pending_count("termux") > 0:
                await alert_admin(
                    bot,
                    f"Воркер {hb['worker_id']} молчит {fmt_duration(database.now() - hb['last_seen'])}. "
                    f"В очереди {pending} заданий.",
                )
    for hb in database.list_heartbeats():
        if database.now() - hb["last_seen"] <= config.HEARTBEAT_STALE_MIN * 60:
            _alerted_workers.discard(hb["worker_id"])

    for job in database.requeue_stale_in_progress(config.JOB_IN_PROGRESS_STALE_MIN * 60):
        if job["status"] == "failed":
            await refund_job(bot, job)
            try:
                await bot.send_message(job["user_id"], texts.DELAY)
            except Exception:
                log.exception("delay message failed for job %s", job["id"])
            await alert_admin(bot, f"Job #{job['id']} завис и исчерпал ретраи — Stars возвращены.")
        else:
            log.info("stale in_progress job %s requeued", job["id"])

    stale_new = [j for j in database.stale_new_jobs(config.JOB_NEW_STALE_MIN * 60) if j["id"] not in _alerted_stale_new]
    if stale_new:
        for j in stale_new:
            _alerted_stale_new.add(j["id"])
        await alert_admin(
            bot,
            f"Очередь не разгребается: {len(stale_new)} заданий ждут более "
            f"{config.JOB_NEW_STALE_MIN // 60} ч.",
        )
    live_stale_new = {j["id"] for j in database.stale_new_jobs(config.JOB_NEW_STALE_MIN * 60)}
    _alerted_stale_new.intersection_update(live_stale_new)

    for job in database.fail_stale_termux_jobs(config.TERMUX_DEAD_REFUND_HOURS * 3600):
        await refund_job(bot, job)
        try:
            await bot.send_message(job["user_id"], texts.DELAY)
        except Exception:
            log.exception("delay message failed for job %s", job["id"])
        await alert_admin(
            bot, f"Termux мёртв более суток — job #{job['id']} отменён, Stars возвращены."
        )


async def monitoring_loop(bot: Bot) -> None:
    await asyncio.sleep(120)
    while True:
        try:
            await monitoring_cycle(bot)
        except Exception:
            log.exception("monitoring cycle failed")
        await asyncio.sleep(config.MONITOR_INTERVAL_SEC)


async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def on_startup(bot: Bot) -> None:
    config.validate()
    database.init_db()
    await bot.set_webhook(
        f"{config.BASE_URL}{config.WEBHOOK_PATH}",
        drop_pending_updates=True,
        allowed_updates=["message", "callback_query", "pre_checkout_query"],
    )
    log.info("webhook set to %s%s", config.BASE_URL, config.WEBHOOK_PATH)
    asyncio.create_task(monitoring_loop(bot))


async def on_shutdown(bot: Bot) -> None:
    await bot.delete_webhook(drop_pending_updates=False)


async def main() -> None:
    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    app = web.Application()
    app["bot"] = bot
    SimpleRequestHandler(dispatcher=dp, bot=bot).register(app, path=config.WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)
    app.router.add_get("/", health)
    app.router.add_get("/worker/jobs", worker_jobs)
    app.router.add_post("/worker/jobs/{job_id}/done", worker_done)
    app.router.add_post("/worker/jobs/{job_id}/error", worker_error)
    app.router.add_post("/worker/heartbeat", worker_heartbeat)

    log.info("starting webhook server on 0.0.0.0:%s", config.PORT)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=config.PORT)
    await site.start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
