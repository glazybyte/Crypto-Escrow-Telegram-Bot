import time, importlib, traceback

from globalState import GlobalState
from imports.payouts import alert_owner, flag_for_owner
from imports.utils import log_message

LOG_FILE = "interval_handler_log"
MAX_TRIES = 5

def timers_checker(bot_state: GlobalState, bot):
    """Runs everything that is due. One failing timer must not stop the others."""
    for id, timer in list(bot_state.get_all_timers().items()):
        if int(time.time()) < timer['next_call_at']:
            continue
        try:
            if timer['type'] == 'interval':
                handle_interval(id, timer, bot, bot_state)
            elif timer['type'] == 'timeout':
                handle_timeout(id, timer, bot, bot_state)
        except Exception as e:
            error_message = f"Timer {id} ({timer['cmd']}, {timer['context']}) failed: {str(e)}\n"
            error_message += ''.join(traceback.format_exception(None, e, e.__traceback__))
            log_message(error_message, LOG_FILE, True)

def handle_interval(id, interval, bot, bot_state):
    interval['next_call_at'] = int(time.time()) + int(interval['interval'])
    bot_state.update_interval(id, interval)
    module = importlib.import_module(interval['cmd'])
    module.interval_up(interval['context'], bot, bot_state)

def handle_timeout(id, timeout, bot, bot_state):
    """The timer is only removed once its action worked. Actions check the status first, so repeating one is safe."""
    try:
        module = importlib.import_module(timeout['cmd'])
        module.timeout_up(timeout['context'], bot, bot_state)
    except Exception as e:
        timeout['tries'] = timeout.get('tries', 0) + 1
        timeout['next_call_at'] = int(time.time()) + 60 * timeout['tries']
        if timeout['tries'] >= MAX_TRIES:
            bot_state.remove_timer(id)
            flag_for_owner(bot_state, str(timeout['context']), f"A timer failed {MAX_TRIES} times: {e}")
            alert_owner(bot_state, bot, f"⚠️ A timer for {timeout['context']} failed {MAX_TRIES} times and was given up: {e}")
        raise
    bot_state.remove_timer(id)

def timer_handler_init(bot_state: GlobalState, bot):
    loaded = False
    while True:
        try:
            if not loaded:
                bot_state.get_all_timers(True)
                bot_state.add_timeout(60*60, 'hourly_cleanup', 'globalState', True)
                loaded = True
            timers_checker(bot_state, bot)
        except Exception as e:
            log_message(f"An error occurred: {str(e)}\n{traceback.format_exc()}", LOG_FILE, True)
        time.sleep(10)
