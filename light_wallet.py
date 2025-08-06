import json
import socket
import threading
import logging
from Wallet import Wallet, WalletManager
from BloomFilter import BloomFilter
from Transaction import Transaction
from UTXO import UTXO
import time
from node_list import NodeList
import os
import hashlib
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import base64
from WalletEncryption import WalletEncryption
import ecdsa
from models import Session, User, UserWallet, StakingWallet
from datetime import timezone, datetime
from dateutil import parser

logger = logging.getLogger(__name__)

class LightWallet:
    def __init__(self, node_host="sterlingx.io", node_port=5002, master_password=None, user_id=None, start_port=5002, end_port=5011):
        self.node_list = NodeList()
        self.node_list.start_scanning(start_port=start_port, end_port=end_port)
        self.node_host = node_host
        self.node_port = node_port
        self.master_password = master_password
        self.user_id = user_id
        self.wallet_encryption = WalletEncryption(master_password) if master_password else None
        self.bloom_filter = BloomFilter(capacity=1000, error_rate=0.001)
        self.utxos = {}
        self.transaction_history = {}
        self.sync_thread = None
        self.running = False
        self.sync_lock = threading.Lock()
        self.socket_lock = threading.Lock()
        
        # Socket configuration
        self.socket_timeout = 10
        self.max_retries = 3
        self.retry_delay = 1
        
        self.connect_to_lowest_port_node()
        self.balances = {}
        self.wallets = {}
        self.load_wallets()
        self.initialize_bloom_filter()
        self.connect_to_node()
        self.start_sync()

    def connect_to_lowest_port_node(self):
        """Connect to the node with the lowest port number"""
        available_nodes = self.node_list.get_available_nodes()
        if not available_nodes:
            logging.error("No available nodes found")
            return False
            
        # Sort nodes by port number
        available_nodes.sort(key=lambda x: x[1])
        
        # Try each node in order until one works
        for node in available_nodes:
            self.node_host = node[0]
            self.node_port = node[1]
            if self.connect_to_node():
                logging.info(f"Successfully connected to node at {self.node_host}:{self.node_port}")
                return True
            logging.warning(f"Failed to connect to node at {self.node_host}:{self.node_port}, trying next node...")
        
        logging.error("Failed to connect to any available node")
        return False
        
    def connect_to_node(self):
        """Connect to the full node"""
        with self.socket_lock:  # Add thread safety
            try:
                # Close existing socket if it exists
                if hasattr(self, 'node_socket') and self.node_socket:
                    try:
                        self.node_socket.close()
                    except Exception as e:
                        logging.warning(f"Error closing existing socket: {e}")
                
                self.node_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.node_socket.settimeout(self.socket_timeout)  # Set socket timeout
                self.node_socket.connect((self.node_host, self.node_port))
                logging.info(f"Connected to node at {self.node_host}:{self.node_port}")
                return True
            except Exception as e:
                logging.error(f"Failed to connect to node at {self.node_host}:{self.node_port}: {e}")
                return False

    def load_wallets(self):
        """Load wallets from database"""
        try:
            if not self.user_id:
                logger.debug("No user_id provided, cannot load wallets")
                self.wallets = {}
                return

            db_session = Session()
            try:
                # Get user's wallets from database
                user = db_session.query(User).filter_by(id=self.user_id).first()
                if not user:
                    logger.warning(f"User {self.user_id} not found")
                    self.wallets = {}
                    return

                # Load regular wallets
                for wallet in user.wallets:
                    try:
                        wallet_data = json.loads(wallet.wallet_data)
                        if isinstance(wallet_data, dict) and 'private_key' in wallet_data and 'address' in wallet_data:
                            self.wallets[wallet_data['name']] = {
                                'private_key': wallet_data['private_key'],
                                'address': wallet_data['address'],
                                'name': wallet_data['name']
                            }
                    except Exception as e:
                        logger.error(f"Error loading wallet data: {e}")
                        continue

                # Load staking wallet
                staking_wallet = db_session.query(StakingWallet).filter_by(user_id=self.user_id).first()
                if staking_wallet:
                    try:
                        # Handle timezone-aware datetime
                        if staking_wallet.start_date:
                            if isinstance(staking_wallet.start_date, str):
                                # If it's a string, parse it properly
                                if staking_wallet.start_date.endswith('Z'):
                                    # Convert 'Z' to '+00:00' for proper parsing
                                    staking_wallet.start_date = staking_wallet.start_date.replace('Z', '+00:00')
                                try:
                                    staking_wallet.start_date = datetime.fromisoformat(staking_wallet.start_date)
                                except ValueError as e:
                                    logger.error(f"Error parsing start_date: {e}")
                                    # If parsing fails, try to parse with dateutil
                                    try:
                                        staking_wallet.start_date = parser.parse(staking_wallet.start_date)
                                    except Exception as e:
                                        logger.error(f"Error parsing start_date with dateutil: {e}")
                                        # If all parsing fails, set to current time
                                        staking_wallet.start_date = datetime.now(timezone.utc)
                            elif staking_wallet.start_date.tzinfo is None:
                                # If naive datetime, assume UTC
                                staking_wallet.start_date = staking_wallet.start_date.replace(tzinfo=timezone.utc)
                    except Exception as e:
                        logger.error(f"Error handling staking wallet start date: {e}")
                        # If there's any error, set to current time
                        staking_wallet.start_date = datetime.now(timezone.utc)

                    self.wallets[f"Staking Wallet {self.user_id}"] = {
                        'private_key': staking_wallet.encrypted_private_key,
                        'address': staking_wallet.wallet_address,
                        'name': f"Staking Wallet {self.user_id}"
                    }

                logger.info(f"Loaded {len(self.wallets)} wallets from database for user {self.user_id}")
            finally:
                db_session.close()
        except Exception as e:
            logger.error(f"Error loading wallets: {e}")
            self.wallets = {}

    def _save_wallets(self):
        """Save wallets to database"""
        try:
            if not self.user_id:
                logger.warning("No user_id provided, cannot save wallets")
                return

            db_session = Session()
            try:
                # Get user
                user = db_session.query(User).filter_by(id=self.user_id).first()
                if not user:
                    logger.warning(f"User {self.user_id} not found")
                    return

                # Save regular wallets
                for name, wallet_data in self.wallets.items():
                    if name.startswith("Staking Wallet"):
                        continue  # Skip staking wallet, it's handled separately

                    # Check if wallet exists
                    existing_wallet = db_session.query(UserWallet).filter_by(
                        user_id=self.user_id,
                        wallet_data=json.dumps(wallet_data)
                    ).first()

                    if not existing_wallet:
                        # Create new wallet
                        new_wallet = UserWallet(
                            user_id=self.user_id,
                            wallet_data=json.dumps(wallet_data)
                        )
                        db_session.add(new_wallet)

                # Save staking wallet
                staking_data = self.wallets.get(f"Staking Wallet {self.user_id}")
                if staking_data:
                    # Check if staking wallet exists by address or user_id
                    staking_wallet = db_session.query(StakingWallet).filter(
                        (StakingWallet.wallet_address == staking_data['address']) |
                        (StakingWallet.user_id == self.user_id)
                    ).first()

                    if staking_wallet:
                        # Update existing staking wallet
                        staking_wallet.encrypted_private_key = staking_data['private_key']
                        staking_wallet.wallet_address = staking_data['address']
                        staking_wallet.user_id = self.user_id  # Ensure correct user_id
                    else:
                        # Create new staking wallet
                        new_staking = StakingWallet(
                            user_id=self.user_id,
                            wallet_address=staking_data['address'],
                            encrypted_private_key=staking_data['private_key']
                        )
                        db_session.add(new_staking)

                db_session.commit()
                logger.info(f"Saved {len(self.wallets)} wallets to database for user {self.user_id}")
            except Exception as e:
                db_session.rollback()
                logger.error(f"Error saving wallets: {e}")
                raise
            finally:
                db_session.close()
        except Exception as e:
            logger.error(f"Error in _save_wallets: {e}")
            raise

    def create_wallet(self, name):
        """Create a new wallet"""
        try:
            # Generate a new wallet
            wallet = Wallet()
            wallet.name = name
            
            # Create wallet data dictionary
            wallet_data = {
                "private_key": wallet.private_key.to_string().hex(),
                "address": wallet.address,
                "name": name
            }
            
            # Add to wallets dictionary
            self.wallets[name] = wallet_data
            
            # Save wallets to file
            self._save_wallets()
            
            # Initialize the wallet in the wallet manager
            self.wallet_manager.wallets = self.wallets
            self.wallet_manager.save_wallets()
            
            # Add address to bloom filter
            self.bloom_filter.add(wallet.address)
            
            # Return the wallet object
            return wallet
        except Exception as e:
            logger.error(f"Error creating wallet: {e}")
            raise

    def import_wallet(self, name, seed_phrase):
        """Import wallet from seed phrase"""
        return self.wallet_manager.import_wallet(name, seed_phrase)

    def import_private_key(self, name, private_key_hex):
        """Import a wallet using a private key"""
        try:
            # Create wallet from private key
            wallet = Wallet()
            wallet.private_key = ecdsa.SigningKey.from_string(bytes.fromhex(private_key_hex), curve=ecdsa.SECP256k1)
            wallet.public_key = wallet.private_key.get_verifying_key()
            wallet.address = wallet.generate_address()
            wallet.name = name
            
            # Add to wallets dictionary
            self.wallets[name] = {
                "private_key": private_key_hex,
                "address": wallet.address,
                "name": name
            }
            
            # Save wallets to file
            self._save_wallets()
            
            return wallet
        except Exception as e:
            logging.error(f"Error importing wallet: {e}")
            raise

    def delete_wallet(self, address):
        """Delete a wallet by address"""
        try:
            # Find wallet by address
            wallet_to_delete = None
            for wallet_name, wallet_data in self.wallets.items():
                try:
                    wallet = Wallet.from_private_key(wallet_data["private_key"])
                    if wallet.address == address:
                        wallet_to_delete = wallet_name
                        break
                except Exception as e:
                    logger.error(f"Error processing wallet {wallet_name}: {e}")
                    continue
            
            if wallet_to_delete:
                # Remove from wallets list
                del self.wallets[wallet_to_delete]
                # Update wallet manager
                self.wallet_manager.wallets = self.wallets
                return True
            return False
        except Exception as e:
            logger.error(f"Error deleting wallet: {e}")
            return False

    def get_private_key(self, address):
        """Get the private key for a wallet address"""
        try:
            # Find the wallet by address
            for wallet_name, wallet_data in self.wallets.items():
                wallet = Wallet.from_private_key(wallet_data["private_key"])
                if wallet.address == address:
                    return wallet_data["private_key"]
            return None
        except Exception as e:
            logger.error(f"Error getting private key: {e}")
            return None

    def _encrypt_private_key(self, private_key, password):
        """Encrypt a private key using the password"""
        try:
            # Generate a salt
            salt = os.urandom(16)
            
            # Derive a key from the password
            kdf = PBKDF2HMAC(
                algorithm=hashes.SHA256(),
                length=32,
                salt=salt,
                iterations=100000,
            )
            key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
            
            # Create a Fernet instance with the key
            f = Fernet(key)
            
            # Encrypt the private key
            encrypted_key = f.encrypt(private_key.encode())
            
            # Combine salt and encrypted key
            return base64.b64encode(salt + encrypted_key).decode()
        except Exception as e:
            logger.error(f"Error encrypting private key: {e}")
            raise

    def _decrypt_private_key(self, encrypted_key, password):
        """Decrypt a private key using the password"""
        try:
            # Decode the combined salt and encrypted key
            data = base64.b64decode(encrypted_key.encode())
            salt = data[:16]
            encrypted_key = data[16:]
            
            # Derive the key from the password
            kdf = PBKDF2HMAC(
                algorithm=hashes.SHA256(),
                length=32,
                salt=salt,
                iterations=100000,
            )
            key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
            
            # Create a Fernet instance with the key
            f = Fernet(key)
            
            # Decrypt the private key
            return f.decrypt(encrypted_key).decode()
        except Exception as e:
            logger.error(f"Error decrypting private key: {e}")
            raise

    def get_utxos(self, address):
        """Get UTXOs for an address"""
        try:
            # Check cache first
            if address in self.utxos:
                cached_data = self.utxos[address]
                if isinstance(cached_data, dict) and 'data' in cached_data:
                    return cached_data['data']
                return cached_data

            # Try up to 3 times to get UTXOs
            for attempt in range(self.max_retries):
                try:
                    # Ensure we have a valid connection
                    if not hasattr(self, 'node_socket') or not self.node_socket:
                        if not self.connect_to_node():
                            logging.warning(f"Failed to connect to node for address {address}")
                            time.sleep(self.retry_delay)
                            continue

                    message = {
                        "type": "get_utxos",
                        "data": {
                            "address": address
                        }
                    }
                    
                    if not self._send_message(message):
                        logging.warning(f"Failed to send UTXO request for address {address}")
                        time.sleep(self.retry_delay)
                        continue
                        
                    response = self._receive_response()
                    if not response:
                        logging.warning(f"No response received for UTXO request for address {address}")
                        time.sleep(self.retry_delay)
                        continue
                        
                    if isinstance(response, dict):
                        if response.get("type") == "success":
                            data = response.get("data", {})
                            if isinstance(data, dict):
                                utxos = data.get("utxos", [])
                            else:
                                utxos = response.get("utxos", [])
                            
                            if not isinstance(utxos, list):
                                utxos = []
                                
                            # Format UTXOs
                            formatted_utxos = []
                            for utxo in utxos:
                                if not isinstance(utxo, dict):
                                    continue
                                    
                                formatted_utxo = {
                                    "txid": str(utxo.get("txid", "")),
                                    "index": int(utxo.get("index", 0)),
                                    "amount": float(utxo.get("amount", 0)),
                                    "address": str(utxo.get("address", address))
                                }
                                formatted_utxos.append(formatted_utxo)
                            
                            # Cache the formatted UTXOs
                            self.utxos[address] = formatted_utxos
                            return formatted_utxos
                            
                    logging.warning(f"Invalid response format for address {address}: {response}")
                    if attempt < self.max_retries - 1:  # Don't sleep on the last attempt
                        time.sleep(self.retry_delay)
                        continue
                except Exception as e:
                    logging.warning(f"Error getting UTXOs for address {address}: {e}")
                    if attempt < self.max_retries - 1:  # Don't sleep on the last attempt
                        time.sleep(self.retry_delay)
                        continue
                    
            return []
                
        except Exception as e:
            logging.warning(f"Error getting UTXOs for address {address}: {e}")
            return []

    def get_balance(self, address):
        """Get balance for an address"""
        try:
            # Check cache first
            if address in self.balances:
                cached_data = self.balances[address]
                if isinstance(cached_data, dict) and 'data' in cached_data:
                    return cached_data['data']
                return cached_data

            # Try to get UTXOs first
            utxos = self.get_utxos(address)
            if utxos:
                # Calculate balance from UTXOs
                balance = sum(float(utxo.get("amount", 0)) for utxo in utxos)
                self.balances[address] = {
                    'data': balance,
                    'timestamp': time.time()
                }
                return balance

            # If no UTXOs, try direct balance request
            for attempt in range(self.max_retries):
                try:
                    # Ensure we have a valid connection
                    if not hasattr(self, 'node_socket') or not self.node_socket:
                        if not self.connect_to_node():
                            logging.warning(f"Failed to connect to node for address {address}")
                            time.sleep(self.retry_delay)
                            continue

                    message = {
                        "type": "get_balance",
                        "data": {
                            "address": address
                        }
                    }
                    
                    if not self._send_message(message):
                        logging.warning(f"Failed to send balance request for address {address}")
                        time.sleep(self.retry_delay)
                        continue
                        
                    response = self._receive_response()
                    if not response:
                        logging.warning(f"No response received for balance request for address {address}")
                        time.sleep(self.retry_delay)
                        continue
                        
                    if isinstance(response, dict):
                        if response.get("type") == "success":
                            data = response.get("data", {})
                            if isinstance(data, dict):
                                balance = float(data.get("balance", 0))
                            else:
                                balance = float(response.get("balance", 0))
                            
                            self.balances[address] = {
                                'data': balance,
                                'timestamp': time.time()
                            }
                            return balance
                            
                    logging.warning(f"Invalid response format for address {address}: {response}")
                    if attempt < self.max_retries - 1:  # Don't sleep on the last attempt
                        time.sleep(self.retry_delay)
                        continue
                except Exception as e:
                    logging.warning(f"Error getting balance for address {address}: {e}")
                    if attempt < self.max_retries - 1:  # Don't sleep on the last attempt
                        time.sleep(self.retry_delay)
                        continue
                    
            return 0
                
        except Exception as e:
            logging.warning(f"Error getting balance for address {address}: {e}")
            return 0

    def create_transaction(self, sender_wallet, receiver_address, amount, fee=1.0):
        """Create a transaction to send coins to a receiver"""
        try:
            # Convert amounts to float
            amount = float(amount)
            fee = float(fee)
            
            # Get current balance from cache and ensure it's a float
            balance = self.balances.get(sender_wallet.address, 0)
            if isinstance(balance, dict):
                balance = balance.get('data', 0)
            elif isinstance(balance, str):
                try:
                    balance = float(balance)
                except ValueError:
                    balance = 0
            balance = float(balance)
            
            if balance < amount + fee:
                raise ValueError(f"Insufficient balance. Available: {balance}, Required: {amount + fee}")
                
            # Get UTXOs and validate they're not spent
            utxos = self.get_utxos(sender_wallet.address)
            if not utxos:
                # Try getting UTXOs again after clearing cache
                if sender_wallet.address in self.utxos:
                    del self.utxos[sender_wallet.address]
                utxos = self.get_utxos(sender_wallet.address)
                if not utxos:
                    raise ValueError("No UTXOs available for this address")
            
            # Filter out spent UTXOs
            unspent_utxos = []
            for utxo in utxos:
                # Check if UTXO is in our cache and marked as spent
                is_spent = False
                for address in self.utxos:
                    if isinstance(self.utxos[address], dict) and 'data' in self.utxos[address]:
                        for cached_utxo in self.utxos[address]['data']:
                            if cached_utxo.get('txid') == utxo['txid'] and cached_utxo.get('index') == utxo['index']:
                                is_spent = True
                                break
                    else:
                        for cached_utxo in self.utxos[address]:
                            if cached_utxo.get('txid') == utxo['txid'] and cached_utxo.get('index') == utxo['index']:
                                is_spent = True
                                break
                if not is_spent:
                    unspent_utxos.append(utxo)
            
            if not unspent_utxos:
                raise ValueError("No unspent UTXOs available for this address")
            
            # Calculate total input amount from unspent UTXOs
            total_input = sum(utxo["amount"] for utxo in unspent_utxos)
            
            # Check if we have enough balance
            if total_input < amount + fee:
                raise ValueError("Insufficient balance")
            
            # Create transaction inputs from unspent UTXOs
            inputs = [{
                "txid": utxo["txid"],
                "output_index": utxo["index"],
                "amount": utxo["amount"],
                "address": utxo["address"]
            } for utxo in unspent_utxos]
            
            # Create transaction outputs
            outputs = [
                {"address": receiver_address, "amount": amount},
                {"address": sender_wallet.address, "amount": total_input - amount - fee}  # Change output
            ]
            
            # Create transaction
            tx = Transaction(
                inputs=inputs,
                outputs=outputs,
                fee=fee,
                nonce=1,  # TODO: Implement proper nonce tracking
                timestamp=int(time.time()),
                sender_address=sender_wallet.address,
                network_id="mainnet",
                chain_id="1",
                rbf=False,
                rbf_attempt=0,
                public_key=sender_wallet.public_key.to_string().hex(),
                signature=None
            )
            
            # Calculate txid
            tx.txid = tx.calculate_txid()
            
            # Sign transaction
            signature = sender_wallet.sign_transaction(tx.to_dict())
            if not signature:
                raise ValueError("Failed to sign transaction")
            
            tx.signature = signature
            
            # Verify signature
            if not tx.verify_signature():
                raise ValueError("Transaction signature verification failed")

            # Clear caches before sending transaction
            if sender_wallet.address in self.balances:
                del self.balances[sender_wallet.address]
            if sender_wallet.address in self.utxos:
                del self.utxos[sender_wallet.address]
            if receiver_address in self.balances:
                del self.balances[receiver_address]
            if receiver_address in self.utxos:
                del self.utxos[receiver_address]

            return tx
        except Exception as e:
            logging.error(f"Error creating transaction: {e}")
            return None

    def get_transaction_history(self, address):
        """Get transaction history for an address"""
        try:
            # Always get fresh transaction history when requested
            message = {
                "type": "get_transaction_history",
                "data": {
                    "address": address
                }
            }
            
            if not self._send_message(message):
                logging.warning(f"Failed to send transaction history request for address {address}")
                return []
                
            response = self._receive_response()
            if not response:
                logging.warning(f"No response received for transaction history request for address {address}")
                return []
                
            if isinstance(response, dict):
                if response.get("type") == "success":
                    # Try different response formats
                    data = response.get("data", {})
                    if isinstance(data, dict):
                        transactions = data.get("transactions", [])
                        if transactions:
                            # Format transactions with type, amount, and timestamp
                            formatted_transactions = []
                            for tx in transactions:
                                # Determine if this is a sent or received transaction
                                tx_type = "sent" if address in [inp.get("address") for inp in tx.get("inputs", [])] else "received"
                                
                                # Get the amount
                                amount = 0
                                if tx_type == "sent":
                                    # Sum up all outputs that aren't change back to sender
                                    for out in tx.get("outputs", []):
                                        if out.get("address") != address:
                                            amount += float(out.get("amount", 0))
                                else:
                                    # Sum up all outputs to this address
                                    for out in tx.get("outputs", []):
                                        if out.get("address") == address:
                                            amount += float(out.get("amount", 0))
                                
                                # Get the counterparty address
                                counterparty = None
                                if tx_type == "sent":
                                    # Find the first output that's not change back
                                    for out in tx.get("outputs", []):
                                        if out.get("address") != address:
                                            counterparty = out.get("address")
                                            break
                                else:
                                    # Find the first input address
                                    for inp in tx.get("inputs", []):
                                        counterparty = inp.get("address")
                                        break
                                
                                formatted_transactions.append({
                                    "type": tx_type,
                                    "amount": amount,
                                    "counterparty": counterparty or "Unknown",
                                    "timestamp": tx.get("timestamp", int(time.time())),
                                    "txid": tx.get("txid", "Unknown")
                                })
                            
                            # Update cache with new data
                            self.transaction_history[address] = {
                                'data': formatted_transactions,
                                'timestamp': time.time()
                            }
                            return formatted_transactions
                    # Try direct response
                    transactions = response.get("transactions", [])
                    if transactions:
                        # Format transactions the same way
                        formatted_transactions = []
                        for tx in transactions:
                            tx_type = "sent" if address in [inp.get("address") for inp in tx.get("inputs", [])] else "received"
                            amount = 0
                            if tx_type == "sent":
                                for out in tx.get("outputs", []):
                                    if out.get("address") != address:
                                        amount += float(out.get("amount", 0))
                            else:
                                for out in tx.get("outputs", []):
                                    if out.get("address") == address:
                                        amount += float(out.get("amount", 0))
                            
                            counterparty = None
                            if tx_type == "sent":
                                for out in tx.get("outputs", []):
                                    if out.get("address") != address:
                                        counterparty = out.get("address")
                                        break
                            else:
                                for inp in tx.get("inputs", []):
                                    counterparty = inp.get("address")
                                    break
                            
                            formatted_transactions.append({
                                "type": tx_type,
                                "amount": amount,
                                "counterparty": counterparty or "Unknown",
                                "timestamp": tx.get("timestamp", int(time.time())),
                                "txid": tx.get("txid", "Unknown")
                            })
                        
                        # Update cache with new data
                        self.transaction_history[address] = {
                            'data': formatted_transactions,
                            'timestamp': time.time()
                        }
                        return formatted_transactions
                else:
                    error = response.get("error", "Unknown error")
                    logging.warning(f"Error getting transaction history for address {address}: {error}")
                    return []
            else:
                logging.warning(f"Invalid response format for address {address}: {response}")
                return []
                
        except Exception as e:
            logging.warning(f"Error getting transaction history for address {address}: {e}")
            return []

    def send_transaction(self, transaction):
        """Send a transaction to the network"""
        if not isinstance(transaction, dict):
            logger.error("Invalid transaction format: not a dictionary")
            return False
        
        try:
            # Validate transaction format
            required_fields = ['txid', 'sender_address', 'receiver', 'amount', 'fee', 'timestamp', 'outputs', 'signature']
            for field in required_fields:
                if field not in transaction:
                    logger.error(f"Transaction missing required field: {field}")
                    return False

            # Clear caches before sending to ensure fresh data
            sender_address = transaction.get('sender_address')
            if sender_address:
                if sender_address in self.utxos:
                    del self.utxos[sender_address]
                if sender_address in self.balances:
                    del self.balances[sender_address]
                if sender_address in self.transaction_history:
                    del self.transaction_history[sender_address]
            
            for output in transaction.get('outputs', []):
                address = output.get('address')
                if address:
                    if address in self.utxos:
                        del self.utxos[address]
                    if address in self.balances:
                        del self.balances[address]
                    if address in self.transaction_history:
                        del self.transaction_history[address]

            # Convert transaction to message format
            message = {
                'type': 'mine_transaction',
                'data': transaction
            }
            
            logger.info(f"Sending transaction to node for mining: {message}")
            
            # Send transaction using the shared socket with proper locking
            if not self._send_message(message):
                logger.error("Failed to send transaction message")
                return False
                
            logger.info("Transaction message sent to node for mining")
            
            # Read response using the shared socket with proper locking
            response = self._receive_response()
            if not response:
                logger.error("No response received for transaction")
                return False
                
            logger.info(f"Received response from node: {response}")
            
            if response.get('type') == 'success':
                # Update UTXO cache with new UTXOs from the response
                if 'data' in response and 'utxos' in response['data']:
                    utxos = response['data']['utxos']
                    if utxos:
                        # Update UTXO cache for the sender
                        if sender_address not in self.utxos:
                            self.utxos[sender_address] = []
                        self.utxos[sender_address].extend(utxos)
                        
                        # Update balance cache
                        balance = sum(float(utxo.get('amount', 0)) for utxo in utxos)
                        self.balances[sender_address] = {
                            'data': balance,
                            'timestamp': time.time()
                        }
                
                # Update transaction history cache
                if 'data' in response and 'transactions' in response['data']:
                    for tx in response['data']['transactions']:
                        address = tx.get('receiver')
                        if address:
                            if address not in self.transaction_history:
                                self.transaction_history[address] = []
                            self.transaction_history[address].append(tx)
                
                # Force refresh all wallet balances after successful transaction
                logger.info("Refreshing all wallet balances after successful transaction")
                self.force_refresh_balances()
                
                return True
            elif response.get('type') == 'error':
                error_msg = response.get('error', 'Unknown error')
                logger.error(f"Node returned error: {error_msg}")
                # If the error indicates the transaction was already mined, return success
                if "already spent" in error_msg.lower():
                    logger.info("Transaction appears to have been mined already")
                    return True
                return False
            else:
                logger.error(f"Unexpected response type: {response.get('type')}")
                return False
                
        except Exception as e:
            logger.error(f"Error in send_transaction: {str(e)}")
            return False

    def start_sync(self):
        """Start syncing with the network"""
        if self.sync_thread and self.sync_thread.is_alive():
            return

        self.running = True
        self.sync_thread = threading.Thread(target=self.sync_wallets, daemon=True)
        self.sync_thread.start()

    def stop_sync(self):
        """Stop syncing with the network"""
        self.running = False
        if hasattr(self, 'sync_thread') and self.sync_thread:
            self.sync_thread.join()

    def sync_wallets(self):
        """Sync wallet data with the node"""
        while self.running:
            try:
                with self.sync_lock:
                    # Create a copy of wallets to avoid dictionary modification during iteration
                    wallets_copy = dict(self.wallets)
                    
                    # Update UTXOs and balances for all our addresses
                    for wallet_name, wallet_data in wallets_copy.items():
                        try:
                            # Get wallet address directly from wallet data
                            address = wallet_data.get("address") if isinstance(wallet_data, dict) else None
                            if not address:
                                logging.error(f"Wallet {wallet_name} has no address")
                                continue
                                
                            # Only clear caches if they're older than 30 seconds
                            current_time = time.time()
                            if address in self.utxos:
                                cached_data = self.utxos[address]
                                if isinstance(cached_data, dict) and current_time - cached_data.get('timestamp', 0) > 30:
                                    del self.utxos[address]
                                elif not isinstance(cached_data, dict) and current_time - self.utxos.get('timestamp', 0) > 30:
                                    del self.utxos[address]
                                    
                            if address in self.balances:
                                cached_data = self.balances[address]
                                if isinstance(cached_data, dict) and current_time - cached_data.get('timestamp', 0) > 30:
                                    del self.balances[address]
                                elif not isinstance(cached_data, dict) and current_time - self.balances.get('timestamp', 0) > 30:
                                    del self.balances[address]
                                
                            # Get fresh UTXOs
                            fresh_utxos = self.get_utxos(address)
                            if fresh_utxos:
                                # Update UTXO cache with timestamp
                                self.utxos[address] = {
                                    'data': fresh_utxos,
                                    'timestamp': current_time
                                }
                                # Calculate and update balance from UTXOs
                                balance = sum(float(utxo.get("amount", 0)) for utxo in fresh_utxos)
                                self.balances[address] = {
                                    'data': balance,
                                    'timestamp': current_time
                                }
                                
                            # Update bloom filter with new addresses
                            self.bloom_filter.add(address)
                        except Exception as e:
                            logging.error(f"Error syncing wallet {wallet_name}: {e}")
                            continue
                    
                    time.sleep(30)  # Sync every 30 seconds
            except Exception as e:
                logging.error(f"Error in sync loop: {e}")
                time.sleep(10)  # Wait before retrying

    def __del__(self):
        """Cleanup when the wallet is destroyed"""
        self.stop_sync()
        if hasattr(self, 'node_socket'):
            self.node_socket.close()

    def _send_message(self, message):
        """Send a message to the node and return True if successful"""
        retries = 0
        while retries < self.max_retries:
            with self.socket_lock:  # Add thread safety
                try:
                    # Close any existing socket before creating a new one
                    if hasattr(self, 'node_socket') and self.node_socket:
                        try:
                            self.node_socket.close()
                        except Exception as e:
                            logger.warning(f"Error closing existing socket: {e}")
                        self.node_socket = None
                    
                    # Create new socket
                    self.node_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    self.node_socket.settimeout(self.socket_timeout)
                    self.node_socket.connect((self.node_host, self.node_port))
                    
                    # Send message
                    self.node_socket.send(json.dumps(message).encode('utf-8') + b"\n")
                    return True
                    
                except socket.timeout:
                    logger.warning(f"Socket timeout while sending message (attempt {retries + 1}/{self.max_retries})")
                    retries += 1
                    time.sleep(self.retry_delay)
                except Exception as e:
                    logger.warning(f"Error sending message to node: {e}")
                    retries += 1
                    time.sleep(self.retry_delay)
        
        logger.error(f"Failed to send message after {self.max_retries} attempts")
        return False

    def _receive_response(self):
        """Receive a response from the node"""
        retries = 0
        while retries < self.max_retries:
            with self.socket_lock:  # Add thread safety
                try:
                    if not hasattr(self, 'node_socket') or not self.node_socket:
                        logger.warning("No node socket available")
                        retries += 1
                        time.sleep(self.retry_delay)
                        continue
                    
                    # Read response in chunks until we get a complete JSON
                    response_data = b""
                    start_time = time.time()
                    
                    while True:
                        try:
                            # Check if we've exceeded the timeout
                            if time.time() - start_time > self.socket_timeout:
                                raise socket.timeout("Response timeout")
                                
                            chunk = self.node_socket.recv(8192)
                            if not chunk:
                                break
                            response_data += chunk
                            try:
                                # Try to parse the JSON
                                response = json.loads(response_data.decode('utf-8'))
                                if response:
                                    # If it's a ping message, ignore it and continue waiting
                                    if response.get("type") == "ping":
                                        response_data = b""  # Reset for next message
                                        continue
                                    return response
                            except json.JSONDecodeError:
                                # If we can't parse the JSON yet, continue reading
                                continue
                        except socket.timeout:
                            logger.warning(f"Socket timeout while receiving response (attempt {retries + 1}/{self.max_retries})")
                            break
                        except Exception as e:
                            logger.warning(f"Error receiving chunk: {e}")
                            break
                    
                    # If we get here, we didn't get a valid response
                    logger.warning(f"No valid response received from node (attempt {retries + 1}/{self.max_retries})")
                    retries += 1
                    time.sleep(self.retry_delay)
                    
                except Exception as e:
                    logger.warning(f"Error receiving response from node: {e}")
                    retries += 1
                    time.sleep(self.retry_delay)
        
        logger.error(f"Failed to receive response after {self.max_retries} attempts")
        return None

    def get_wallets(self):
        """Get all wallets with their current balances."""
        try:
            wallets_data = []
            for wallet_name, wallet_data in self.wallets.items():
                try:
                    # Get wallet address directly from wallet data
                    address = wallet_data.get("address")
                    if not address:
                        logging.warning(f"Wallet {wallet_name} has no address")
                        continue
                    
                    # Get balance from cache with proper format handling
                    balance = 0
                    if address in self.balances:
                        cached_data = self.balances[address]
                        if isinstance(cached_data, dict) and 'data' in cached_data:
                            balance = cached_data['data']
                    
                    wallets_data.append({
                        'name': wallet_name,
                        'address': address,
                        'balance': balance
                    })
                except Exception as e:
                    logging.error(f"Error getting balance for wallet {wallet_name}: {str(e)}")
                    # Use zero balance if there's an error
                    wallets_data.append({
                        'name': wallet_name,
                        'address': wallet_data.get("address", ""),
                        'balance': 0
                    })
            return wallets_data
        except Exception as e:
            logging.error(f"Error in get_wallets: {str(e)}")
            raise

    def initialize_bloom_filter(self):
        """Initialize the bloom filter with existing addresses"""
        try:
            for wallet_name, wallet_data in self.wallets.items():
                try:
                    # Get wallet address directly from wallet data
                    address = wallet_data.get("address")
                    if address:
                        self.bloom_filter.add(address)
                except Exception as e:
                    logger.error(f"Error adding address to bloom filter for wallet {wallet_name}: {e}")
                    continue
        except Exception as e:
            logger.error(f"Error initializing bloom filter: {e}")
            raise

    def get_wallet_manager(self):
        """Get the wallet manager"""
        return self.wallet_manager

    def get_wallet_manager_wallets(self):
        """Get the wallets from the wallet manager"""
        return self.wallet_manager.wallets

    def get_wallet_manager_wallet(self, name):
        """Get a wallet from the wallet manager"""
        return self.wallet_manager.get_wallet(name)

    def get_wallet(self, name):
        """Get a wallet by name"""
        if name in self.wallets:
            return Wallet.from_dict(self.wallets[name])
        return None

    def get_wallet_by_address(self, address):
        """Get a wallet by its address."""
        for wallet_name, wallet_data in self.wallets.items():
            try:
                wallet = Wallet.from_private_key(wallet_data["private_key"])
                if wallet.address == address:
                    wallet.name = wallet_name  # Set the wallet name
                    return wallet
            except Exception as e:
                logging.error(f"Error creating wallet from data: {e}")
                continue
        return None

    def _remove_utxo_from_cache(self, txid, output_index):
        """Remove a UTXO from the cache"""
        try:
            # Find and remove the UTXO from all cached addresses
            for address in list(self.utxos.keys()):
                if isinstance(self.utxos[address], dict) and 'data' in self.utxos[address]:
                    utxos = self.utxos[address]['data']
                    self.utxos[address]['data'] = [utxo for utxo in utxos 
                                                 if not (utxo['txid'] == txid and utxo['index'] == output_index)]
                else:
                    utxos = self.utxos[address]
                    self.utxos[address] = [utxo for utxo in utxos 
                                         if not (utxo['txid'] == txid and utxo['index'] == output_index)]
        except Exception as e:
            logger.error(f"Error removing UTXO from cache: {e}")

    def _remove_utxo_from_cache(self, txid, output_index):
        """Remove a UTXO from the cache"""
        try:
            # Find and remove the UTXO from all cached addresses
            for address in list(self.utxos.keys()):
                if isinstance(self.utxos[address], dict) and 'data' in self.utxos[address]:
                    utxos = self.utxos[address]['data']
                    self.utxos[address]['data'] = [utxo for utxo in utxos 
                                                 if not (utxo['txid'] == txid and utxo['index'] == output_index)]
                else:
                    utxos = self.utxos[address]
                    self.utxos[address] = [utxo for utxo in utxos 
                                         if not (utxo['txid'] == txid and utxo['index'] == output_index)]
        except Exception as e:
            logger.error(f"Error removing UTXO from cache: {e}") 

    def force_refresh_balances(self):
        """Force refresh all wallet balances by clearing caches and fetching fresh data"""
        try:
            # Clear all caches
            self.balances = {}
            self.utxos = {}
            self.transaction_history = {}
            
            # Get fresh data for all wallets
            wallets_data = []
            for wallet_name, wallet_data in self.wallets.items():
                try:
                    address = wallet_data.get("address")
                    if not address:
                        logging.warning(f"Wallet {wallet_name} has no address")
                        continue
                    
                    # Get fresh UTXOs with retries
                    for attempt in range(3):  # Use fixed retry count like original
                        try:
                            # Create a new socket for this request using a context manager
                            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                                sock.settimeout(10)  # Use fixed timeout like original
                                sock.connect((self.node_host, self.node_port))
                                
                                # Send UTXO request
                                message = {
                                    "type": "get_utxos",
                                    "data": {
                                        "address": address
                                    }
                                }
                                sock.send(json.dumps(message).encode('utf-8') + b"\n")
                                
                                # Read response
                                response_data = b""
                                while True:
                                    try:
                                        chunk = sock.recv(8192)
                                        if not chunk:
                                            break
                                        response_data += chunk
                                        
                                        try:
                                            response = json.loads(response_data.decode('utf-8'))
                                            if response and response.get("type") == "success":
                                                utxos = response.get("data", {}).get("utxos", [])
                                                if utxos:
                                                    # Calculate balance from UTXOs
                                                    balance = sum(float(utxo.get("amount", 0)) for utxo in utxos)
                                                    self.balances[address] = {
                                                        'data': balance,
                                                        'timestamp': time.time()
                                                    }
                                                    
                                                    wallets_data.append({
                                                        'name': wallet_name,
                                                        'address': address,
                                                        'balance': balance
                                                    })
                                                    break
                                                else:
                                                    # No UTXOs found, use 0 balance
                                                    wallets_data.append({
                                                        'name': wallet_name,
                                                        'address': address,
                                                        'balance': 0
                                                    })
                                                    break
                                            elif response and response.get("type") == "ping":
                                                # Ignore ping messages
                                                continue
                                            else:
                                                raise ValueError("Invalid response format")
                                        except json.JSONDecodeError:
                                            continue
                                    except socket.timeout:
                                        break
                                break  # Success, exit retry loop                            
                        except Exception as e:
                            logging.warning(f"Error getting UTXOs for {address} (attempt {attempt + 1}): {e}")
                            if attempt < 2:  # Use fixed retry count like original
                                time.sleep(1)  # Use fixed delay like original
                            continue
                    
                except Exception as e:
                    logging.error(f"Error refreshing balance for wallet {wallet_name}: {str(e)}")
                    wallets_data.append({
                        'name': wallet_name,
                        'address': wallet_data.get("address", ""),
                        'balance': 0
                    })
            
            return wallets_data
        except Exception as e:
            logging.error(f"Error in force_refresh_balances: {str(e)}")
            raise 

    def create_staking_wallet(self, user_id):
        """Create a staking wallet for a user if it doesn't exist"""
        try:
            db_session = Session()
            try:
                # First check if a staking wallet already exists for this user
                existing_wallet = db_session.query(StakingWallet).filter_by(user_id=user_id).first()
                if existing_wallet:
                    # If it exists, load it into memory
                    wallet_data = {
                        "private_key": existing_wallet.encrypted_private_key,
                        "address": existing_wallet.wallet_address,
                        "name": f"Staking Wallet {user_id}"
                    }
                    self.wallets[wallet_data["name"]] = wallet_data
                    
                    # Create and return a Wallet object
                    wallet = Wallet.from_private_key(existing_wallet.encrypted_private_key)
                    wallet.name = wallet_data["name"]
                    return wallet

                # If no existing wallet, create a new one
                wallet = Wallet()
                
                # Create wallet data dictionary
                wallet_data = {
                    "private_key": wallet.private_key.to_string().hex(),
                    "address": wallet.address,
                    "name": f"Staking Wallet {user_id}"
                }
                
                # Add to wallets dictionary
                self.wallets[wallet_data["name"]] = wallet_data
                
                # Create new staking wallet in database
                new_staking = StakingWallet(
                    user_id=user_id,
                    wallet_address=wallet.address,
                    encrypted_private_key=wallet.private_key.to_string().hex()
                )
                db_session.add(new_staking)
                db_session.commit()
                
                # Add address to bloom filter
                self.bloom_filter.add(wallet.address)
                
                return wallet
            except Exception as e:
                db_session.rollback()
                raise
            finally:
                db_session.close()
        except Exception as e:
            logger.error(f"Error creating staking wallet: {e}")
            raise

    def get_staking_wallet(self, user_id):
        """Get the staking wallet for a user"""
        try:
            wallet_name = f"Staking Wallet {user_id}"
            if wallet_name in self.wallets:
                return self.wallets[wallet_name]
            return None
        except Exception as e:
            logger.error(f"Error getting staking wallet: {e}")
            return None

    def withdraw_from_staking(self, user_id, amount, destination_address):
        """Withdraw from staking wallet (1/60th every 30 days)"""
        try:
            # First try to get the staking wallet from the wallet file
            wallet_name = f"Staking Wallet {user_id}"
            if wallet_name not in self.wallets:
                # If not in wallet file, try to get it from the database
                db_session = Session()
                try:
                    staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user_id).first()
                    if not staking_wallet:
                        raise ValueError("Staking wallet not found")
                    
                    # Handle timezone-aware datetime
                    if staking_wallet.start_date:
                        if isinstance(staking_wallet.start_date, str):
                            if staking_wallet.start_date.endswith('Z'):
                                staking_wallet.start_date = staking_wallet.start_date.replace('Z', '+00:00')
                            staking_wallet.start_date = datetime.fromisoformat(staking_wallet.start_date)
                        elif staking_wallet.start_date.tzinfo is None:
                            staking_wallet.start_date = staking_wallet.start_date.replace(tzinfo=timezone.utc)
                    
                    # Create wallet data dictionary from database record
                    wallet_data = {
                        "private_key": staking_wallet.encrypted_private_key,
                        "address": staking_wallet.wallet_address,
                        "name": wallet_name
                    }
                    
                    # Add to wallets dictionary and save
                    self.wallets[wallet_name] = wallet_data
                    self._save_wallets()
                finally:
                    db_session.close()
            
            # Get wallet data and create a proper Wallet object
            wallet_data = self.wallets[wallet_name]
            wallet = Wallet.from_private_key(wallet_data["private_key"])
            wallet.name = wallet_name
            
            # Get current balance
            balance = self.get_balance(wallet.address)
            
            # Calculate maximum withdrawal amount (1/60th of total staked)
            max_withdrawal = balance / 60
            
            if amount > max_withdrawal:
                raise ValueError(f"Maximum withdrawal amount is {max_withdrawal} STX")
            
            # Get UTXOs for the staking wallet
            utxos = self.get_utxos(wallet.address)
            if not utxos:
                raise ValueError("No UTXOs available for this address")
            
            # Create transaction
            transaction = {
                'inputs': [],
                'outputs': [
                    {
                        'address': destination_address,
                        'amount': amount
                    },
                    {
                        'address': wallet.address,
                        'amount': balance - amount - 1.0  # Subtract fee
                    }
                ],
                'fee': 1.0,
                'timestamp': int(time.time()),
                'nonce': 1,
                'network_id': 'mainnet',
                'chain_id': '1',
                'rbf': False,
                'rbf_attempt': 0,
                'sender_address': wallet.address,
                'receiver': destination_address,
                'amount': amount
            }
            
            # Create transaction inputs from UTXOs
            for utxo in utxos:
                transaction['inputs'].append({
                    'txid': utxo['txid'],
                    'output_index': utxo['index'],
                    'amount': utxo['amount'],
                    'address': utxo['address']
                })
            
            # Calculate transaction ID
            tx_string = f"{transaction['network_id']}{transaction['chain_id']}{transaction['sender_address']}{destination_address}{amount}{transaction['fee']}{transaction['timestamp']}{transaction['nonce']}{json.dumps(transaction['inputs'], sort_keys=True)}"
            transaction['txid'] = hashlib.sha256(tx_string.encode()).hexdigest()
            
            # Sign the transaction
            signature = wallet.sign_transaction(transaction)
            if not signature:
                raise ValueError("Failed to sign transaction")
            
            transaction['signature'] = signature
            transaction['public_key'] = wallet.public_key.to_string().hex()
            
            # Send transaction
            if self.send_transaction(transaction):
                return True
            
            return False
        except Exception as e:
            logger.error(f"Error withdrawing from staking: {e}")
            raise 
