from imports.ltc_transaction_checker import check_deposits

def dogeTransactionChecker(publicKey):
    return check_deposits('doge', 'dogecoin', publicKey)
