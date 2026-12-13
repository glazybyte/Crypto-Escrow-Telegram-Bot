from decimal import Decimal
from web3 import Web3
from imports.bsc_wallet_balance import ERC20_ABI, USDT_CONTRACT_ADDRESS
from imports.payouts import PayoutError
from imports.simple_bnb_transaction import BSC_RPC_URL, empty_wallet, get_gas_price, send_step
from imports.utils import log_message, private_key_to_bsc_address

USDT_ABI = ERC20_ABI + [
    {
        "constant": False,
        "inputs": [
            {"name": "_to", "type": "address"},
            {"name": "_value", "type": "uint256"}
        ],
        "name": "transfer",
        "outputs": [{"name": "", "type": "bool"}],
        "payable": False,
        "stateMutability": "nonpayable",
        "type": "function"
    }
]
USDT_GAS_LIMIT = 60_000

def send_gas_funding(web3, fee_wallet_key, receiver, transfers, log_file):
    """Tops the escrow wallet up with enough BNB to pay for its USDT transfers."""
    gas_price = web3.to_wei(1, 'gwei')
    missing = gas_price * USDT_GAS_LIMIT * transfers - web3.eth.get_balance(receiver)
    if missing <= 0:
        return
    fee_wallet = private_key_to_bsc_address(fee_wallet_key)
    if web3.eth.get_balance(fee_wallet) < missing + gas_price * 21_000:
        raise PayoutError(f"Fee wallet {fee_wallet} has too little BNB to pay for gas, top it up")
    signed_tx = web3.eth.account.sign_transaction({
        'nonce': web3.eth.get_transaction_count(fee_wallet),
        'to': receiver,
        'value': missing,
        'gas': 21_000,
        'gasPrice': gas_price,
        'chainId': 56
    }, fee_wallet_key)
    tx_hash = web3.eth.send_raw_transaction(signed_tx.raw_transaction)
    if web3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)['status'] != 1:
        raise PayoutError("Sending BNB for gas to the escrow wallet failed")
    log_message(f"✅ Sent {web3.from_wei(missing, 'ether')} BNB for gas: {web3.to_hex(tx_hash)}", log_file)

def send_usdt_bnb_transaction(address, private_key, recipient_address, tradeDetails, fee_wallet_key, record, steps):
    """Pays fee, broker and seller straight from the escrow wallet. Returns the seller's hash, raises if anything failed."""
    web3 = Web3(Web3.HTTPProvider(BSC_RPC_URL))
    contract = web3.eth.contract(address=USDT_CONTRACT_ADDRESS, abi=USDT_ABI)
    fee_wallet = private_key_to_bsc_address(fee_wallet_key)

    def units(amount):
        return int(Decimal(amount) * 10 ** 18)
    fee, broker_fee = units(tradeDetails['fee']), units(tradeDetails['broker_fee'])
    transfers = [
        (fee_wallet, fee),
        (tradeDetails['brokerAddress'], broker_fee),
        (recipient_address, units(tradeDetails['tradeAmount']) - fee - broker_fee),
    ]
    transfers = [(Web3.to_checksum_address(to), amount) for to, amount in transfers if amount > 0]

    remaining = len(transfers) - web3.eth.get_transaction_count(address)
    if remaining > 0:
        send_gas_funding(web3, fee_wallet_key, address, remaining, address)

    def transfer(recipient, amount):
        if contract.functions.balanceOf(address).call() < amount:
            raise Exception("the escrow wallet does not hold enough USDT")
        # send_step sets the real nonce
        return contract.functions.transfer(recipient, amount).build_transaction({
            'from': address, 'nonce': 0, 'gas': USDT_GAS_LIMIT, 'gasPrice': get_gas_price(web3), 'chainId': 56
        })

    for step, (recipient, amount) in enumerate(transfers):
        tx_hash = send_step(web3, private_key, step, lambda: transfer(recipient, amount), record, steps, address)

    # Everyone is paid. Getting the unused gas back is a bonus and must not fail the payout
    try:
        send_step(web3, private_key, len(transfers), lambda: empty_wallet(web3, address, fee_wallet), lambda *a: None, {}, address, retries=1)
    except Exception as e:
        log_message(f"Couldn't claim back leftover BNB: {e}", address)
    return tx_hash
