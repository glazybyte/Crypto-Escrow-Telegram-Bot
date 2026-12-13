import inspect, requests
from decimal import Decimal
from globalState import GlobalState
def generateWallet(action_id: str, bot_state: GlobalState):
    caller_frame = inspect.stack()[1]
    tradeDetails = {}
    if action_id.startswith('TRADE'):
        tradeDetails = bot_state.get_var(action_id)
    elif action_id.startswith('TXID'):
        tradeDetails = bot_state.get_tx_var(action_id)
    else:
        print(f"Invalid action id supplied: {action_id}")
        return False
    if tradeDetails['currency'] == 'LTC':
        import imports.ltcwalletgen as m
        wallet = m.generate_litecoin_wallet();
        bot_state.save_wallet_info(action_id, wallet['mnemonic'], wallet['private_key'], wallet['bech32_address'], 'LTC',inspect.getmodule(caller_frame[0]).__name__.split('.')[1])
        return wallet['bech32_address']
    elif tradeDetails['currency'] == 'SOL (Solana)' or tradeDetails['currency'] == 'USDT (Solana)':
        from imports.solwalletgen import generate_solana_wallet
        wallet = generate_solana_wallet()
        bot_state.save_wallet_info(action_id, wallet['mnemonic'], wallet['private_key'], wallet['public_address'], 'SOL', inspect.getmodule(caller_frame[0]).__name__.split('.')[1])
        return wallet['public_address']
    elif tradeDetails['currency'] == 'BNB (BSC Bep-20)' or tradeDetails['currency'] == 'USDT (BSC Bep-20)':
        from imports.bscwalletgen import generate_bsc_wallet
        wallet = generate_bsc_wallet()
        bot_state.save_wallet_info(action_id, wallet['mnemonic'], wallet['private_key'], wallet['address'], 'BSC', inspect.getmodule(caller_frame[0]).__name__.split('.')[1])
        return wallet['address']
    elif tradeDetails['currency'] == 'DOGE':
        from imports.dogewalletgen import generate_doge_wallet
        wallet = generate_doge_wallet()
        bot_state.save_wallet_info(action_id, wallet['mnemonic'], wallet['private_key'], wallet['address'], 'DOGE', inspect.getmodule(caller_frame[0]).__name__.split('.')[1])
        return wallet['address']

def escrow_wallet_has_funds(address: str, currency: str) -> bool:
    """True if a payment has reached the escrow wallet. LTC and DOGE count unconfirmed payments,
    Solana only sees finalized ones (a few seconds behind).
    Raises if the network could not be checked, so callers never mistake "unknown" for "empty"."""
    if currency in ('LTC', 'DOGE'):
        if currency == 'LTC':
            from imports.ltc_transaction_checker import ltcTransactionChecker as check
        else:
            from imports.doge_transaction_checker import dogeTransactionChecker as check
        result = check(address)[0]
        if result['code'] == 'error':
            raise RuntimeError(result['message'])
        return result['amount'] + result['pending'] > 0
    return escrow_balance(address, currency) > 0

def escrow_balance(address: str, currency: str) -> Decimal:
    """What the escrow wallet holds right now, in the trade's currency. Raises if it could not be checked."""
    if currency in ('LTC', 'DOGE'):
        # final_balance already leaves out money we are sending away
        response = requests.get(f"https://api.blockcypher.com/v1/{currency.lower()}/main/addrs/{address}/balance", timeout=15)
        response.raise_for_status()
        return Decimal(response.json()['final_balance']) / Decimal(10 ** 8)
    if currency in ('SOL (Solana)', 'USDT (Solana)'):
        from imports.solwalletbalance import get_finalized_sol_balance, USDT_MINT_ADDRESS
        try:
            token = USDT_MINT_ADDRESS if currency == 'USDT (Solana)' else None
            return Decimal(get_finalized_sol_balance(address, token)[0]['amount'])
        except Exception as e:
            # A wallet that never received USDT has no token account yet
            if token and 'could not find account' in str(e):
                return Decimal(0)
            raise
    if currency in ('BNB (BSC Bep-20)', 'USDT (BSC Bep-20)'):
        from imports.bsc_wallet_balance import get_finalized_bsc_balance, USDT_CONTRACT_ADDRESS
        token = USDT_CONTRACT_ADDRESS if currency == 'USDT (BSC Bep-20)' else None
        return Decimal(get_finalized_bsc_balance(address, token, confirmations=0)[0]['amount'])
    raise ValueError(f"Unknown currency: {currency}")

def escrow_transfers_sent(address: str) -> int:
    """How many transfers a BSC escrow wallet has made."""
    from imports.bsc_wallet_balance import web3
    return web3.eth.get_transaction_count(web3.to_checksum_address(address))
