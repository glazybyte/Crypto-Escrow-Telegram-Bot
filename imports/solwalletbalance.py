from solana.rpc.api import Client
from spl.token.instructions import get_associated_token_address
from solders.pubkey import Pubkey
import base58, requests
from decimal import Decimal
USDT_MINT_ADDRESS = 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
def get_finalized_sol_balance(public_address: str, spl_token: str = None) -> float:
    public_key = Pubkey(base58.b58decode(public_address))
    client = Client("https://api.mainnet-beta.solana.com")
    if spl_token:
        mint_pubkey = Pubkey(base58.b58decode(spl_token))
        token_account_pubkey = get_associated_token_address(public_key, mint_pubkey)
        try:
            response = client.get_token_account_balance(token_account_pubkey, commitment="finalized")
        except Exception as e:
            response = e
        if 'could not find account' in str(response):
            return [{"publicKey": public_address, "amount": Decimal(0)}, f"https://solscan.io/account/{public_address}"] # never received this token
        if isinstance(response, Exception):
            raise response
    else:
        response = client.get_balance(public_key, commitment="finalized")
    if getattr(response, 'value', None) is None:
        raise RuntimeError(f"Solana did not return a balance: {response}") # unknown is not the same as empty
    if spl_token:
        amount = Decimal(response.value.ui_amount_string)
    else:
        amount = (int(response.value) / Decimal(10**9))  # Convert lamports to SOL
    return [{"publicKey": public_address, "amount": amount}, f"https://solscan.io/account/{public_address}"]

def get_sol_price():
    url = "https://api.coingecko.com/api/v3/simple/price"
    params = {"ids": "solana", "vs_currencies": "usd"}
    
    try:
        response = requests.get(url, params=params)
        response.raise_for_status()  # Raise an error for bad responses (4xx, 5xx)
        data = response.json()
        return data.get("solana", {}).get("usd", 0)
    except requests.RequestException as e:
        print(f"Error fetching SOL price: {e}")
        return None


# Testing
#print(get_finalized_sol_balance("9eeneoxQmxbYFTrffFS5rDz1VsdCpQuzd4D67UNE5D8W", USDT_MINT_ADDRESS))
