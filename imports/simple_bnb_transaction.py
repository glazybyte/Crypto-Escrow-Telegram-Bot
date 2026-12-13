import time
from decimal import Decimal
from web3 import Web3
from imports.payouts import PayoutError
from imports.utils import log_message, private_key_to_bsc_address

BSC_RPC_URL = "https://bsc-dataseed.binance.org/"
GAS_LIMIT = 21_000
MAX_GAS_PRICE_GWEI = 1

def get_gas_price(web3):
    return min(web3.eth.gas_price, web3.to_wei(MAX_GAS_PRICE_GWEI, 'gwei'))

def send_step(web3, private_key, step, build_tx, record, steps, log_file, retries=3, delay=5):
    """Makes transfer number `step` of an escrow wallet exactly once and returns its hash.

    Escrow wallets are new and only used for this, so transfer N always uses nonce N. The network
    accepts each nonce once, which makes it safe to call this again after any kind of failure.
    """
    sender = private_key_to_bsc_address(private_key)
    error = None
    for attempt in range(retries):
        if attempt:
            time.sleep(delay)
        try:
            if web3.eth.get_transaction_count(sender) > step:
                return find_transfer(web3, steps.get(str(step), []), step)
            tx = {**build_tx(), 'nonce': step, 'chainId': 56}
            signed_tx = web3.eth.account.sign_transaction(tx, private_key)
            tx_hash = web3.to_hex(signed_tx.hash)
            record(step, tx_hash) # before sending, so it is known even if the reply gets lost
            web3.eth.send_raw_transaction(signed_tx.raw_transaction)
            receipt = web3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        except PayoutError:
            raise
        except Exception as e:
            error = e
            log_message(f"⚠️ Transfer {step + 1}, attempt {attempt + 1}/{retries} failed: {e}", log_file)
            continue
        if receipt['status'] != 1:
            raise PayoutError(f"Transfer {step + 1} was reverted by the network: {tx_hash}")
        log_message(f"✅ Transfer {step + 1} confirmed: {tx_hash}", log_file)
        return tx_hash
    raise PayoutError(f"Transfer {step + 1} failed: {error}")

def find_transfer(web3, hashes, step):
    """The transfer already happened. Find out which attempt it was and whether it worked."""
    for tx_hash in hashes:
        try:
            receipt = web3.eth.get_transaction_receipt(tx_hash)
        except Exception:
            continue # this attempt never made it
        if receipt['status'] != 1:
            raise PayoutError(f"Transfer {step + 1} was reverted by the network: {tx_hash}")
        return tx_hash
    raise Exception(f"transfer was already made, but its receipt was not found")

def bnb_transfer(web3, recipient, amount_wei):
    return {'to': Web3.to_checksum_address(recipient), 'value': amount_wei, 'gas': GAS_LIMIT, 'gasPrice': get_gas_price(web3)}

def empty_wallet(web3, sender, recipient):
    """Transfer of everything that is left after paying for gas."""
    tx = bnb_transfer(web3, recipient, 0)
    tx['value'] = web3.eth.get_balance(sender) - tx['gas'] * tx['gasPrice']
    if tx['value'] <= 0:
        raise Exception("not enough balance left to pay for gas")
    return tx

def send_bnb_transaction(address, private_key, recipient_address, tradeDetails, fee_wallet_key, record, steps):
    """Pays fee, broker and seller one after the other. Returns the seller's hash, raises if anything failed."""
    web3 = Web3(Web3.HTTPProvider(BSC_RPC_URL))
    first = []
    if Decimal(tradeDetails['fee']) > 0:
        first.append((private_key_to_bsc_address(fee_wallet_key), tradeDetails['fee']))
    if Decimal(tradeDetails['broker_fee']) > 0:
        first.append((tradeDetails['brokerAddress'], tradeDetails['broker_fee']))

    for step, (recipient, amount) in enumerate(first):
        amount_wei = web3.to_wei(Decimal(amount), 'ether')
        send_step(web3, private_key, step, lambda: bnb_transfer(web3, recipient, amount_wei), record, steps, address)
    # Seller gets the rest, minus gas
    return send_step(web3, private_key, len(first), lambda: empty_wallet(web3, address, recipient_address), record, steps, address)
