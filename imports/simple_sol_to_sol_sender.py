import base64
import base58
from solathon.core.instructions import transfer
from solathon import Client, Transaction, PublicKey, Keypair
from decimal import Decimal
from imports.payouts import PayoutError, wait_for_solana
from solana.constants import SYSTEM_PROGRAM_ID
from solathon.core.instructions import Instruction, AccountMeta
import struct

def sol_to_lamports(sol_amount_str):
    # Convert SOL amount (string) to Decimal
    sol_amount = Decimal(sol_amount_str)
    # Convert to lamports (1 SOL = 1,000,000,000 lamports)
    lamports = int(sol_amount * Decimal(1_000_000_000))
    return lamports

def is_account_initialized(client: Client, pub_key):
    """Check if a Solana account is initialized (exists)."""
    try:
        # get_balance is a plain number, and 0 for an account that does not exist
        return client.get_balance(pub_key) > 0
    except Exception as e:
        return False  # API error, assume a new account

def send_sol_transaction(address, hex_private_key, recipient_address, tradeDetails, fee_payer_private_key, record):
    """One transaction that pays fee, broker and seller. Returns its signature once confirmed, raises otherwise."""
    client = Client("https://api.mainnet-beta.solana.com")

    RENT_EXEMPT_BALANCE = client.get_minimum_balance_for_rent_exemption(0)

    brokerAddress = None
    if tradeDetails['brokerTrade']:
        brokerAddress = tradeDetails['brokerAddress']

    #Escrow Wallet
    private_key_base58 = base58.b58encode(bytes.fromhex(hex_private_key)).decode('utf-8')
    keypair = Keypair.from_private_key(private_key_base58)
    #Fee Wallet
    fee_wallet_key_base58 = base58.b58encode(bytes.fromhex(fee_payer_private_key)).decode('utf-8')
    fee_wallet_keypair = Keypair.from_private_key(fee_wallet_key_base58)


    our_fee = sol_to_lamports(tradeDetails['fee'])
    broker_fee = sol_to_lamports(tradeDetails['broker_fee'])
    expected_amount = sol_to_lamports(tradeDetails['tradeAmount'])
    fee = 5000 # network fee, one signature

    sender_balance = client.get_balance(keypair.public_key)
    if sender_balance < expected_amount:
        raise PayoutError(f"Escrow wallet holds {sender_balance} lamports, expected at least {expected_amount}")

    # A new Solana account must receive at least the rent exempt balance
    if broker_fee > 0 and not is_account_initialized(client, PublicKey(brokerAddress)):
        broker_fee = max(broker_fee, RENT_EXEMPT_BALANCE)

    # Seller gets everything that is left, so the escrow wallet ends up empty
    seller_amount = sender_balance - our_fee - broker_fee - fee
    if seller_amount <= 0:
        raise PayoutError("The amount to send is too low to cover the transaction fee.")
    if seller_amount < RENT_EXEMPT_BALANCE and not is_account_initialized(client, PublicKey(recipient_address)):
        raise PayoutError("The amount to send is too low to open the seller's account.")

    # Create transfer instructions
    instructions = []

    #Dev's fee cut
    if our_fee > 0:
        instructions.append(transfer(
            from_public_key=keypair.public_key,
            to_public_key=fee_wallet_keypair.public_key,
            lamports=our_fee
        ))

    # Broker's cut
    if broker_fee > 0:
        instructions.append(transfer(
            from_public_key=keypair.public_key,
            to_public_key=PublicKey(brokerAddress),
            lamports=broker_fee
        ))

    # Recepient's amount
    instructions.append(transfer(
        from_public_key=keypair.public_key,
        to_public_key=PublicKey(recipient_address),
        lamports=seller_amount
    ))

    transaction = Transaction(instructions=instructions, signers=[keypair])
    # print(transaction.instructions)
    # Send the transaction
    signature = client.send_transaction(transaction)
    record(0, signature)
    wait_for_solana(signature)
    return signature
