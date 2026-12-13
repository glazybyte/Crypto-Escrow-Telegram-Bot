from decimal import Decimal
import requests

CONFIRMATIONS = 3

def check_deposits(coin, explorer, publicKey):
    """Adds up everything the wallet has received and not spent yet."""
    try:
        # Without our token: errors contain the URL and end up in the logs
        response = requests.get(f"https://api.blockcypher.com/v1/{coin}/main/addrs/{publicKey}?unspentOnly=true", timeout=15)
        if response.status_code != 200:
            return [{"code": "error", "message": f"Failed to retrieve data. Status code: {response.status_code}", "publicKey": publicKey}, ""]
        data = response.json()
        confirmed, pending, link = 0, 0, ""
        for deposit in (data.get('txrefs') or []) + (data.get('unconfirmed_txrefs') or []):
            if deposit.get('tx_output_n', 0) < 0 or deposit.get('spent'):
                continue # not money this wallet holds
            if deposit.get('confirmations', 0) >= CONFIRMATIONS:
                confirmed += deposit['value']
                link = link or f"https://blockchair.com/{explorer}/transaction/{deposit['tx_hash']}" # newest first
            else:
                pending += deposit['value']
        code = "confirmed" if confirmed else "unconfirmed" if pending else "undetected"
        return [{"code": code, "amount": Decimal(confirmed) / 10**8, "pending": Decimal(pending) / 10**8, "publicKey": publicKey}, link]
    except Exception as e:
        return [{"code": "error", "message": f"An error occurred: {e}", "publicKey": publicKey}, ""]

def ltcTransactionChecker(publicKey):
    return check_deposits('ltc', 'litecoin', publicKey)
