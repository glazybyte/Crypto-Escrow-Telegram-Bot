"""
This can help when something goes wrong while releasing payment automatically.


"""

import dotenv

from imports.utils import decrypt_text

# Example usage with your wallet data
dotenv.load_dotenv()
wallet = {"tradeId": "TRADE464348587794", "memonic": "WZqDZMmr6Fu8TIRxPKLnxqlQq+to6WBwHDimJdUT0t46UXRJF3LOZmYFzizs47e9jNzkB/Kc93TteREmi1gAJWRFHpWCEfdxR8NEkbkhNnsQoj8IjQnnaw==", "secretKey": "oB1/op2gyzQdHJIsfhK5YbZYoky4BfiY/solF5hYrxRJSKqyKrYbQg73An42cifh27IUwEr1v7Gh6IhROlE+DJ1E3z2DnxhNdwWJ2FhgsM0=", "publicKey": "DNaL1QXpd5TrzDuos2vSxVRcwAgrNmnZKn", "currency": "DOGE", "tradeType": "escrow", "__time_added": 1741692825}

print(decrypt_text(wallet['memonic']))
print(decrypt_text(wallet['secretKey']))
