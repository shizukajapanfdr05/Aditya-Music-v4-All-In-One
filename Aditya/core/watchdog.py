import asyncio
import logging
import os

LOG = logging.getLogger("MusicBot")


async def watchdog(clients, interval: int = 120, max_fails: int = 3, timeout: int = 30,
                   first_delay: int = 120, exit_fn=None):
    """Har 2 minute mein Telegram se poochta hai 'kya tum sun rahe ho?'.
    Lagatar 3 baar jawab na mile (bot chup/deaf ho gaya) to process band kar deta hai,
    aur Render use apne aap dobara chalu kar deta hai."""
    exit_fn = exit_fn or os._exit
    fails = 0
    await asyncio.sleep(first_delay)
    while True:
        try:
            for c in clients:
                await asyncio.wait_for(c.get_me(), timeout=timeout)
            if fails:
                LOG.info("Health check wapas theek ho gaya")
            fails = 0
        except Exception as e:
            fails += 1
            LOG.warning("Health check fail %d/%d: %r", fails, max_fails, e)
            if fails >= max_fails:
                LOG.error("Telegram connection mar gaya — process restart kar raha hoon (Render dobara chalu karega)")
                logging.shutdown()
                exit_fn(1)
                return
        await asyncio.sleep(interval)
