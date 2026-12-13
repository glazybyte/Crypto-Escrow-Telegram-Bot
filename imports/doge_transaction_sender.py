from blockcypher import create_unsigned_tx, make_tx_signatures, broadcast_signed_transaction
from blockcypher.api import get_address_full
from ecdsa import SECP256k1, SigningKey
from decimal import Decimal, ROUND_DOWN
from imports.payouts import PayoutError
from imports.utils import log_message

# Function to convert a hex private key to WIF format
# def hex_to_wif(hex_key, compressed=True):
#     extended_key = 'c0' + hex_key  # 0xc0 is the Dogecoin mainnet prefix
#     if compressed:
#         extended_key += '01'
#     first_sha256 = hashlib.sha256(bytes.fromhex(extended_key)).hexdigest()
#     second_sha256 = hashlib.sha256(bytes.fromhex(first_sha256)).hexdigest()
#     checksum = second_sha256[:8]
#     final_key = extended_key + checksum
#     wif = base58.b58encode(bytes.fromhex(final_key)).decode('utf-8')
#     return wif

# Function to get the public key from a private key in hex format
def privkey_to_pubkey(hex_key):
    priv_key = SigningKey.from_string(bytes.fromhex(hex_key), curve=SECP256k1)
    pub_key = priv_key.get_verifying_key().to_string('compressed').hex()
    return pub_key


def send_doge_transaction(doge_address, doge_private_key_hex, recipient_address, tradeDetails, api_token, escrow_fee_wallet_address, record):
    """One transaction that pays fee, broker and seller. Returns its hash once the network accepted it, raises otherwise."""
    log_file = doge_address
    doge_public_key_hex = privkey_to_pubkey(doge_private_key_hex)


    amount_to_send = Decimal(tradeDetails['tradeAmount']) * Decimal('1e8')  # In LTC
    escrow_fee_satoshi = 0
    broker_fee_satoshi = 0
    amount_to_send_satoshis = int(amount_to_send.quantize(Decimal('1'), rounding=ROUND_DOWN))  # Convert to satoshis


    if Decimal(tradeDetails["fee"])>0:
        escrow_fee_satoshi = Decimal(tradeDetails["fee"]) * Decimal('1e8')
        escrow_fee_satoshi = int(Decimal(escrow_fee_satoshi).quantize(Decimal('1'), rounding=ROUND_DOWN))
    if tradeDetails["brokerTrade"]:
        broker_fee_satoshi = Decimal(tradeDetails["broker_fee"]) * Decimal('1e8')
        broker_fee_satoshi = int(Decimal(broker_fee_satoshi).quantize(Decimal('1'), rounding=ROUND_DOWN))

    # Fetch UTXO details for the address
    address_details = get_address_full(address=doge_address, coin_symbol='doge', api_key=api_token)
    utxos = []

    # Extract UTXOs from txs
    for tx in address_details['txs']:
        if tx.get('confirmations', 1) < 1:
            continue
        for idx, output in enumerate(tx['outputs']):
            if doge_address in (output.get('addresses') or []) and not output.get('spent_by'):
                utxos.append({
                    'tx_hash': tx['hash'],
                    'tx_output_n': idx,
                    'value': output['value']
                })

    # All deposits are spent together, a payment may have come in parts
    if not utxos:
        raise PayoutError("No confirmed deposit found in the escrow wallet")
    value = sum(utxo['value'] for utxo in utxos)  # In satoshis
    log_message(f"{len(utxos)} UTXOs, value: {value}", log_file)

    # Set aside for now, below the seller gets back whatever the network doesn't need
    fee_satoshis = 20_000_000 * len(utxos)
    amount_to_send_satoshis = amount_to_send_satoshis - fee_satoshis - escrow_fee_satoshi - broker_fee_satoshi
    log_message(f"Sending {str(amount_to_send_satoshis)} Satoshi with fee of {str(fee_satoshis)}", log_file)

    if value < amount_to_send_satoshis + fee_satoshis + escrow_fee_satoshi + broker_fee_satoshi:
        raise PayoutError("The confirmed deposits don't cover this payout")
    if amount_to_send_satoshis <= 0:
        raise PayoutError("Nothing is left to send after the fees")
    change_amount_satoshis = value - (amount_to_send_satoshis + fee_satoshis + escrow_fee_satoshi + broker_fee_satoshi)
    inputs = [{'address': doge_address}]
    outputs = []
    if Decimal(tradeDetails['fee'])>0:
        outputs.append({'address': escrow_fee_wallet_address, 'value': escrow_fee_satoshi})

    if Decimal(tradeDetails["broker_fee"])>0:
        outputs.append({'address': tradeDetails["brokerAddress"], 'value': broker_fee_satoshi})
    if change_amount_satoshis > 0:
        amount_to_send_satoshis += change_amount_satoshis
    outputs.append({'address': recipient_address, 'value': amount_to_send_satoshis})

    unsigned_tx = create_unsigned_tx(inputs=inputs, outputs=outputs, coin_symbol='doge', api_key=api_token, preference='low')
    outputs.pop()
    outputs.append({'address': recipient_address, 'value': amount_to_send_satoshis+fee_satoshis-unsigned_tx['tx']['fees']})
    unsigned_tx = create_unsigned_tx(inputs=inputs, outputs=outputs, coin_symbol='doge', api_key=api_token, preference='low' ,)

    log_message(f"Unsigned TX: {unsigned_tx}", log_file)

    # Sign the transaction
    privkey_list = [doge_private_key_hex]
    pubkey_list = [doge_public_key_hex]
    tx_signatures = make_tx_signatures(txs_to_sign=unsigned_tx['tosign'], privkey_list=privkey_list, pubkey_list=pubkey_list)
    #tx_signatures[0] = tx_signatures[0] + '01'

    log_message(f"Signed signatures: {tx_signatures}", log_file)

    # Broadcast the signed transaction
    log_message("Broadcasting TX", log_file)
    response = broadcast_signed_transaction(unsigned_tx=unsigned_tx, signatures=tx_signatures, pubkeys=pubkey_list, coin_symbol='doge', api_key=api_token)

    log_message(f"Transaction Push Response: {response}", log_file)
    tx_hash = (response.get('tx') or {}).get('hash')
    if response.get('error') or response.get('errors') or not tx_hash:
        raise PayoutError(f"The network refused the transaction: {response.get('error') or response.get('errors')}")
    record(0, tx_hash)
    return tx_hash
