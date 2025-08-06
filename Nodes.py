import argparse
import sys
import time
import threading
from multiprocessing import Queue, cpu_count
import logging
import socket
import heapq
import hashlib
import json
import queue
import getpass
try:
    from Wallet import Wallet, WalletManager
    from Blockchain import Blockchain
    from Miner import Miner
    from P2p import P2PNetwork
    from Transaction import Transaction
    from Block import Block
except ImportError as e:
    print(f"Import error: {e}")
    sys.exit(1)

builtin_print = print
builtin_print("Imports completed successfully")

# Global variables
mining_active = True
current_block_height = 0
default_miner_wallet = None

class ConnectionErrorFilter(logging.Filter):
    def filter(self, record):
        msg = record.getMessage().lower()
        return not ("connection refused" in msg or "timed out" in msg)

def create_transaction(wallet, receiver, amount, fee=1):
    if amount <= 0 or fee < 0:
        raise ValueError("Amount must be positive and fee non-negative")
    
    # Get the next nonce for this wallet
    blockchain = Blockchain()  # This will load the existing blockchain
    last_nonce = blockchain.get_last_nonce(wallet.address)
    next_nonce = last_nonce + 1
    
    # Create transaction with proper parameters
    tx = Transaction(
        inputs=[],  # Will be filled by the wallet
        outputs=[
            {
                "address": receiver,
                "amount": float(amount)
            }
        ],
        fee=float(fee),
        nonce=next_nonce,
        sender_address=wallet.address,
        signature=None  # Will be signed by the wallet
    )
    
    # Sign the transaction
    tx.signature = wallet.sign_transaction(tx)
    
    return tx.to_dict()

def initialize_genesis_wallet(wallet_manager):
    builtin_print("Initializing genesis wallet")
    hardcoded_private_key = ""
    hardcoded_address = ""
    if "genesis" not in wallet_manager.wallets:
        genesis_wallet = Wallet.from_private_key(hardcoded_private_key)
        calculated_address = genesis_wallet.address
        if calculated_address != hardcoded_address:
            logging.warning(f"Calculated address {calculated_address} does not match provided address {hardcoded_address}. Using calculated address.")
        wallet_manager.wallets["genesis"] = genesis_wallet.to_dict()
        wallet_manager.save_wallets()
        genesis_address = genesis_wallet.address
        builtin_print(f"Genesis wallet added with address: {genesis_address}")
        return genesis_address
    else:
        genesis_wallet = wallet_manager.get_wallet("genesis")
        if genesis_wallet:
            genesis_address = genesis_wallet.address
            builtin_print(f"Loaded existing genesis wallet with address: {genesis_address}")
            return genesis_address
        else:
            builtin_print("Failed to load genesis wallet - corrupted data")
            sys.exit(1)

def mining_thread(blockchain, mining_active, p2p=None, miner=None):
    """Thread for mining blocks."""
    try:
        # Initialize mining parameters
        last_log_time = 0
        log_interval = 5  # Log every 5 seconds
        block_interval = 1  # Target time between blocks in seconds
        
        logging.info("Mining thread started")
        
        while mining_active:
            try:
                # Use the Miner class to create and mine a new block
                new_block = miner.mine_block()
                
                # Add the block to the blockchain
                if blockchain.add_block(new_block):
                    # Broadcast the new block to peers if P2P network is available
                    if p2p:
                        # Convert block to dictionary for broadcasting
                        block_dict = new_block.to_dict()
                        p2p.broadcast_block(block_dict)
                    
                    # Log mining progress
                    current_time = time.time()
                    if current_time - last_log_time >= log_interval:
                        logging.debug(f"Mined block {new_block.index} with hash {new_block.hash}")
                        last_log_time = current_time
                
                # Wait for the target block interval
                time.sleep(block_interval)
                
            except Exception as e:
                logging.debug(f"Error in mining loop: {e}")
                time.sleep(1)
                
    except Exception as e:
        logging.error(f"Error in mining thread: {e}")
        mining_active = False

def start_mining(miner, num_blocks=0, p2p=None):
    """Start mining blocks."""
    global mining_active
    try:
        # Initialize message queue
        message_queue = Queue() if not p2p else p2p.message_queue

        # Start mining thread
        mining_active = True
        print(f"Starting to mine {'indefinitely' if num_blocks == 0 else f'{num_blocks} blocks'}")
        mining_thread_instance = threading.Thread(
            target=mining_thread,
            args=(miner.blockchain, mining_active, p2p, miner),
            daemon=True
        )
        mining_thread_instance.start()
        print("Mining thread started")

        # Wait for blocks if specified
        if num_blocks > 0:
            while current_block_height < num_blocks and mining_active:
                time.sleep(1)
            mining_active = False
            mining_thread_instance.join()

    except KeyboardInterrupt:
        print("\nStopping mining...")
        mining_active = False
        if 'mining_thread_instance' in locals() and mining_thread_instance:
            mining_thread_instance.join()
        sys.exit(0)
    except Exception as e:
        print(f"Error in mining: {e}")
        mining_active = False
        if 'mining_thread_instance' in locals() and mining_thread_instance:
            mining_thread_instance.join()
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description='SterlingX Node')
    parser.add_argument('--network', help='Network address in format host:port')
    parser.add_argument('--bootstrap', nargs='+', help='Bootstrap nodes in format host:port')
    parser.add_argument('--db', help='Database file path')
    args = parser.parse_args()

    # Initialize wallet manager
    wallet_manager = WalletManager("wallets.json")
    
    # Create premined wallet if it doesn't exist
    if not wallet_manager.get_wallet("premined"):
        wallet_manager.create_wallet("premined")
    
    # Get premined wallet
    premined_wallet = wallet_manager.get_wallet("premined")
    if not premined_wallet:
        print("Failed to create premined wallet")
        sys.exit(1)

    if not args.network:
        blockchain = Blockchain(db_file=args.db, genesis_address=premined_wallet.address)
        p2p = None
        print("Running in standalone mode")
    else:
        try:
            host, port = args.network.split(':')
            port = int(port)
            print(f"Network mode: {host}:{port}")
        except ValueError as e:
            print(f"Invalid network format: {args.network} - {e}")
            sys.exit(1)

        message_queue = Queue()
        self_address = (host, port)
        is_first_node = not args.bootstrap or all(node == self_address for node in args.bootstrap)
        
        if is_first_node:
            blockchain = Blockchain(db_file=args.db, genesis_address=premined_wallet.address)
            try:
                # Try to create P2P server, but handle Address already in use error
                try:
                    p2p = P2PNetwork(host, port, blockchain, message_queue, args.bootstrap)
                    print(f"First node initialized with P2P server on {host}:{port}")
                except socket.error as e:
                    if "Address already in use" in str(e):
                        print(f"Warning: P2P server address {host}:{port} already in use, running in solo mode")
                        p2p = None
                    else:
                        print(f"Failed to initialize P2P server: {e}")
                        sys.exit(1)
            except Exception as e:
                print(f"Failed to initialize node: {e}")
                sys.exit(1)
        else:
            blockchain = Blockchain(db_file=args.db, genesis_address=premined_wallet.address)
            try:
                # Try to create P2P server, but handle Address already in use error
                try:
                    p2p = P2PNetwork(host, port, blockchain, message_queue, args.bootstrap)
                    print(f"Node initialized with P2P server on {host}:{port}, bootstrapping from {args.bootstrap}")
                except socket.error as e:
                    if "Address already in use" in str(e):
                        print(f"Warning: P2P server address {host}:{port} already in use, running in solo mode")
                        p2p = None
                    else:
                        print(f"Failed to initialize P2P server: {e}")
                        sys.exit(1)
            except Exception as e:
                print(f"Failed to initialize node: {e}")
                sys.exit(1)

        if p2p:
            try:
                threading.Thread(target=p2p.start_server, daemon=True).start()
                print("P2P server thread started")
            except Exception as e:
                print(f"Failed to start P2P server thread: {e}")
                sys.exit(1)
        else:
            print("P2P server not started, running in solo mode")

    miner = Miner(blockchain, premined_wallet)
    print("Miner initialized")

    if args.network:
        print("Entering main loop")
        try:
            # Start mining in a separate thread
            start_mining(miner, num_blocks=0, p2p=p2p)
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("Shutting down...")
            mining_active = False
            if p2p and hasattr(p2p, 'server') and p2p.server:
                try:
                    p2p.server.close()
                except Exception as e:
                    print(f"Error closing P2P server: {e}")
            sys.exit(0)
    else:
        print("No action specified (e.g., --blocks, --create-wallet, --send-tx). Exiting.")
        sys.exit(0)

if __name__ == "__main__":
    main()
