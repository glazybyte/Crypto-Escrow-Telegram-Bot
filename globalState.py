import json, inspect, time, random, copy, threading, psutil, os
from concurrent.futures import ThreadPoolExecutor

from imports.utils import log_message, encrypt_text
from databaseClass import MySQLDatabase

class GlobalState:  
    
    def __init__(self, enabledb, host='', port=6969, user='', password='', database=''):
        self.state = {
            "lockmanager": {},
            "user_data": {},
            "escrow": {},
            "waiting_for_input": {},
            "wallet_checker_queue": {},
            "wallets": {},
            "items": {},
            "txs": {},
            "intervals_timeouts": {}
        }
        self.config = {}
        self._locks = {}
        if (enabledb.lower() in ['true', 'yes', 'yeah', 'yup', 'certainly', 'sex']):
            self.enabledb = True
        else:
            self.enabledb = False
        
        if self.enabledb:
            self.database = MySQLDatabase(
                host= host,
                port= port,
                user= user,
                password= password,
                database= database
            )
        
    def lock(self, name):
        """Lock for one trade, order, item or user: `with self.lock(id):`. It is always released, also after
        an error, and the same thread may take it again. Always take an item's lock before its seller's."""
        return self._locks.setdefault(str(name), threading.RLock())

    def set_var(self, var: str, new_value: dict):
        with self.lock(var):
            new_value['__last_access'] = int(time.time())
            self.state['escrow'][var] = new_value
            if self.enabledb:
                self.database.send_data_trade(var, new_value)

    def get_var(self, var: str):
        """The trade, or False if there is none with this ID."""
        with self.lock(var):
            if self.enabledb:
                trade = self.database.retrieve_data_trade(var)
                if not trade:
                    return False
                self.state['escrow'][var] = trade
            return self.state['escrow'].get(var, False)

    def lockUser(self, user: str):
        self.state["lockmanager"][user] = True

    def unlockUser(self, user: str):
        self.state["lockmanager"][user] = False

    def isUserLocked(self, user: str):
        return self.state["lockmanager"].get(user, False)

    def getUser(self, userid:str):
        with self.lock(userid):
            user = self.state["user_data"].get(userid)
            if user is None and self.enabledb:
                user = self.database.retrieve_data_user_trade(userid)
            elif user is not None:
                user['__last_access'] = int(time.time())
                return user
            user = {
                "currentTrade": "",
                "shopName": "none",
                "shopDesc": "none",
                "shopStatus": "enabled",
                "shopItems": [],
                "userStatus": "enabled",
                **(user or {})
            }
            self.setUser(userid, user)
            return user

    def setUser(self, userid: str, data):
        with self.lock(userid):
            data['__last_access'] = int(time.time())
            self.state["user_data"][userid] = data
            if self.enabledb:
                self.database.send_data_user_trade(userid, data)

    def setUserTrade(self, userid: str, id: str):
        with self.lock(userid):
            user = self.getUser(userid)
            user['currentTrade'] = id
            self.setUser(userid, user)

    def getUserTrade(self, userid: str):
        return self.getUser(userid)['currentTrade']

    def set_waiting_for_input(self, chat_id: str, context, input_type = 'text', cmd='none'):
        """For commands that need a follow-up (listitem, addstock, shop, help). Only the latest one counts.
        Trades and orders don't use this: their buttons carry the ID and their questions come from the saved trade."""
        caller_frame = inspect.stack()[1]
        chat_id = str(chat_id)
        if input_type == 'button':
            context = {
                'message_id': context[0].message_id,
                'chat_id': context[0].chat_id,
                'intended_user': chat_id
            } | (context[1] if len(context) > 1 else {})
        if cmd == 'none':
            cmd = inspect.getmodule(caller_frame[0]).__name__
        self.state["waiting_for_input"][chat_id] = {'context': context, 'input_type': input_type, 'cmd': cmd, 'user': chat_id, '__last_access': int(time.time())}

    def _get_waiting(self, chat_id, field):
        return self.state["waiting_for_input"].get(str(chat_id), {}).get(field, False)

    def get_waiting_for_input_context(self, chat_id: str):
        return self._get_waiting(chat_id, 'context')

    def get_waiting_for_input_user(self, chat_id: str):
        return self._get_waiting(chat_id, 'user')

    def get_waiting_for_input_type(self, chat_id: str):
        return self._get_waiting(chat_id, 'input_type')

    def get_waiting_for_cmd(self, chat_id: str):
        return self._get_waiting(chat_id, 'cmd')

    def clear_waiting_for_input(self, chat_id: str):
        self.state["waiting_for_input"].pop(str(chat_id), None)

    def save_wallet_info(self, tradeId: str, memonic: str, secretKey: str, publicKey: str, currency: str, tradeType='escrow'):
        with self.lock(tradeId):
            wallet = {
                "tradeId": tradeId,
                "memonic": memonic,
                "secretKey": secretKey,
                "publicKey": publicKey,
                "currency": currency,
                "tradeType": tradeType,
                "__time_added": int(time.time())
            }
            self.state["wallets"][tradeId] = wallet
            encrypted = {**wallet, 'memonic': encrypt_text(memonic), 'secretKey': encrypt_text(secretKey)}
            log_message("Wallet generation Successful!\n"+json.dumps(encrypted), publicKey)
            if self.enabledb:
                self.database.send_data_wallets(tradeId, wallet)

    def get_wallet_info(self, tradeId: str):
        with self.lock(tradeId):
            if tradeId not in self.state["wallets"] and self.enabledb:
                self.state["wallets"][tradeId] = self.database.retrieve_data_wallets(tradeId)
            return self.state["wallets"][tradeId]

    def add_address_to_check_queue(self,publicKey: str, tradeId: str,  currency: str, claimed=False):
        """Watches a wallet for payments, adding it again restarts the time. claimed: the buyer says to have paid."""
        entry = {
            "tradeId":tradeId,
            "currency": currency,
            "claimed": claimed,
            "__time_added": int(time.time())
        }
        self.state["wallet_checker_queue"][publicKey] = entry
        if self.enabledb:
            self.database.send_data_wallet_checker_queue(publicKey, entry)

    def get_address_info(self,publicKey: str):
        if publicKey not in self.state["wallet_checker_queue"] and self.enabledb:
            return self.database.retrieve_data_wallet_checker_queue(publicKey)
        return self.state["wallet_checker_queue"].get(publicKey)

    def get_all_queue_addresses(self):
        """A copy, the queue may change while it is being worked through."""
        if self.enabledb:
            self.state["wallet_checker_queue"] = self.database.fetch_all_wallet_checker_queue()
        return dict(self.state["wallet_checker_queue"])

    def remove_address_from_queue(self, publicKey: str):
        if self.enabledb:
            self.database.delete_wallet_checker_queue(publicKey)
        self.state["wallet_checker_queue"].pop(publicKey, None)

    def add_item(self,item_id: str, item_details: dict):
        with self.lock(item_id):
            item_details['__last_access'] = int(time.time())
            self.state["items"][item_id] = item_details
            with self.lock(item_details['seller']):
                user = self.getUser(item_details['seller'])
                if item_id not in user["shopItems"]:
                    user["shopItems"].append(item_id)
                    self.setUser(item_details['seller'], user)
            if self.enabledb:
                self.database.send_data_items(item_id, copy.deepcopy(item_details))

    def get_item_details(self, item_id: str):
        """The item, or False if there is none with this ID."""
        with self.lock(item_id):
            item = self.state["items"].get(item_id)
            if not item and self.enabledb:
                item = self.database.retrieve_data_items(item_id)
                if item:
                    self.state["items"][item_id] = item
            if not item:
                return False
            item['__last_access'] = int(time.time())
            return item

    def remove_item(self, item_id):
        with self.lock(item_id):
            item_details = self.get_item_details(item_id)
            if not item_details:
                return
            with self.lock(item_details['seller']):
                user = self.getUser(item_details['seller'])
                if item_id in user["shopItems"]:
                    user["shopItems"].remove(item_id)
                    self.setUser(item_details['seller'], user)
            if self.enabledb:
                self.database.delete_item(item_id)
            self.state["items"].pop(item_id, None)

    def set_tx_var(self, tx_id: str, new_value: dict):
        with self.lock(tx_id):
            new_value['__last_access'] = int(time.time())
            self.state['txs'][tx_id] = new_value
            if self.enabledb:
                self.database.send_data_txns(tx_id, copy.deepcopy(new_value))

    def get_tx_var(self, tx_id: str):
        """The shop order, or None if there is none with this ID."""
        with self.lock(tx_id):
            tx = self.state['txs'].get(tx_id)
            if not tx and self.enabledb:
                tx = self.database.retrieve_data_txns(tx_id)
                if tx:
                    self.state['txs'][tx_id] = tx
            if not tx:
                return None
            tx['__last_access'] = int(time.time())
            return tx

    def watch_open_trades(self):
        """At startup: older versions stopped watching wallets of trades that were still waiting for money."""
        watched = self.get_all_queue_addresses()
        for trade_id in self.database.find_trades('open'):
            trade = self.get_var(trade_id)
            if trade and trade.get('ourAddress') and trade['ourAddress'] not in watched:
                self.add_address_to_check_queue(trade['ourAddress'], trade_id, trade['currency'])

    def find_unfinished_payouts(self):
        """IDs of trades and shop orders whose payout failed or was interrupted, or that wait for the owner for another reason."""
        if self.enabledb:
            return self.database.find_unfinished_payouts()
        return [
            id for table in ('escrow', 'txs') for id, details in list(self.state[table].items())
            if details and (details.get('status', '').startswith('release[') or details.get('needs_owner'))
        ]

    def add_interval(self, reoccur_after, context, cmd):
        id = "IN"+''.join([str(random.randint(0, 9)) for _ in range(12)])
        self.state['intervals_timeouts'][id] = {
            'type': 'interval',
            'interval': reoccur_after,
            'context': context,
            'cmd': cmd,
            'next_call_at': int(time.time()) + int(reoccur_after)
        }
        if self.enabledb:
            self.database.send_data_intervals_timeouts(id, self.state['intervals_timeouts'][id]['type'], self.state['intervals_timeouts'][id]['context'], self.state['intervals_timeouts'][id]['cmd'], self.state['intervals_timeouts'][id]['next_call_at'])
        return id
    
    def update_interval(self, id, data):
        self.state['intervals_timeouts'][id] = data
        if self.enabledb:
            self.database.send_data_intervals_timeouts(id, self.state['intervals_timeouts'][id]['type'], self.state['intervals_timeouts'][id]['context'], self.state['intervals_timeouts'][id]['cmd'], self.state['intervals_timeouts'][id]['next_call_at'])
    
    def remove_timer(self, interval_timeout_id):
        self.state["intervals_timeouts"].pop(interval_timeout_id, None)
        if self.enabledb:
            self.database.delete_interval_timeout(interval_timeout_id)

    def add_timeout(self, reoccur_after, context, cmd='none', is_local=False):
        if cmd == 'none':
            caller_frame = inspect.stack()[1]
            cmd = inspect.getmodule(caller_frame[0]).__name__
        id = "TI"+''.join([str(random.randint(0, 9)) for _ in range(12)])
        self.state['intervals_timeouts'][id] = {
            'type': 'timeout',
            'context': context,
            'cmd': cmd,
            'next_call_at': int(time.time()) + int(reoccur_after)
        }
        if self.enabledb and not is_local:
            self.database.send_data_intervals_timeouts(id, self.state['intervals_timeouts'][id]['type'], self.state['intervals_timeouts'][id]['context'], self.state['intervals_timeouts'][id]['cmd'], self.state['intervals_timeouts'][id]['next_call_at'])
        return id
    
    def get_all_timers(self, is_init=False):
        if self.enabledb and is_init:
            self.state['intervals_timeouts'] = self.database.fetch_all_data_intervals_timeouts()
        return self.state['intervals_timeouts']
    
    def get_seller_items(self, seller_id: str):
        seller_item_ids = copy.deepcopy(self.getUser(seller_id)['shopItems'])
        all_seller_items = []
        with ThreadPoolExecutor() as executor:
            futures = []
            for item_id in seller_item_ids:
                future = executor.submit(self.get_item_details, item_id)
                futures.append(future)
            for future in futures:
                item = future.result()
                if not item or item['toggle'] == 'disabled':
                    continue
                if 'id' in item:
                    item['item_id'] = item.pop('id', None)
                all_seller_items.append(item)
        return all_seller_items
    
    def load_config(self, file_name):
        
        try:
            with open(os.path.join(os.getcwd(), file_name), "r", encoding="utf-8") as file:
                self.config = json.load(file)
        
        except Exception as e:
            print(f"Unexpected error while loading config: {e}")

        return True
    
    def save_config(self, file_name):
        
        try:
            file_path = os.path.join(os.getcwd(), file_name)
            with open(file_path, "w", encoding="utf-8") as file:
                json.dump(self.config, file, indent=4)
        except Exception as e:
            print(f"Unexpected error while saving config: {e}")

LIMITS = {'user_data': 20_000, 'txs': 15_000, 'escrow': 15_000, 'items': 30_000}

def print_usage(base):
    print('-------------------------------------------------------------')
    for name, limit in LIMITS.items():
        print(f"{name} length: {len(base[name])}, ussage: {(len(base[name])/limit)*100}%")
    memory_usage = psutil.Process(os.getpid()).memory_info().rss / (1024 ** 2)
    print(f"\nMemory Usage: {memory_usage:.2f} MB")
    print('-------------------------------------------------------------')

def timeout_up(context, bot, bot_state: GlobalState):
    """Hourly: forgets cached data that is safe in the database."""
    base = bot_state.state
    now = int(time.time())
    print('Cleaner Initiating...')

    # Without a database this cache is the only copy, so nothing may be dropped
    if bot_state.enabledb:
        def forget(name, is_old):
            for key, value in list(base[name].items()):
                if is_old(value):
                    with bot_state.lock(key):
                        base[name].pop(key, None)
        def idle(seconds):
            return lambda value: now - value.get('__last_access', 0) >= seconds
        forget('txs', lambda tx: tx['status'].startswith('close') and tx['status'] != 'close[delivered]')
        forget('items', idle(60*60))
        forget('user_data', idle(60*60))
        for name, limit in LIMITS.items():
            # Still almost full: forget more, starting with what was idle the longest
            for minutes in (50, 40, 30, 0):
                if len(base[name]) < limit * 0.95:
                    break
                forget(name, idle(minutes*60))

    print('Cleaner Finished')
    print_usage(base)
    bot_state.add_timeout(60*60, 'hourly_cleanup', 'globalState', True)
