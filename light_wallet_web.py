import os
import json
import threading
import time
import logging
from flask import Flask, request, jsonify, render_template, send_from_directory, session, redirect, url_for, flash
from light_wallet import LightWallet
from Wallet import Wallet
from UTXO import UTXO
from Transaction import Transaction
from flask_cors import CORS
from logging.handlers import RotatingFileHandler
import sys
import signal
import atexit
import tempfile
import shutil
import subprocess
import webbrowser
from pathlib import Path
from werkzeug.serving import make_server
import hashlib
from models import Session as DBSession, User, UserWallet, StakingWallet, GlobalSettings
from auth import login_required, get_current_user, authenticate_user, register_user
from datetime import datetime, timezone, timedelta
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from dotenv import load_dotenv
import secrets
import base64
import bcrypt
from werkzeug.middleware.proxy_fix import ProxyFix

# Load environment variables
load_dotenv('.env.development')

# Configure logging
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)
os.environ['WERKZEUG_RUN_MAIN'] = 'true'

# Set up logging
logging.basicConfig(level=logging.INFO, handlers=[])  # Remove default handlers
logger = logging.getLogger(__name__)

# Get the home directory and create .sterlingx directory if it doesn't exist
home_dir = os.path.expanduser("~")
wallet_dir = os.path.join(home_dir, ".sterlingx")
wallet_file = os.path.join(wallet_dir, "wallets.json")
log_file = os.path.join(wallet_dir, "light_wallet_web.log")

# Create .sterlingx directory if it doesn't exist
os.makedirs(wallet_dir, exist_ok=True)

# Create a file handler
file_handler = RotatingFileHandler(log_file, maxBytes=1024*1024, backupCount=5)
file_handler.setLevel(logging.INFO)

# Create a formatter and add it to the handler
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
file_handler.setFormatter(formatter)

# Add the handler to the logger
logger.addHandler(file_handler)

# Disable console output for all loggers
for handler in logging.getLogger().handlers:
    logging.getLogger().removeHandler(handler)

class LightWalletWeb:
    def __init__(self):
        self.app = Flask(__name__)
        from werkzeug.middleware.proxy_fix import ProxyFix
        self.app.wsgi_app = ProxyFix(self.app.wsgi_app, x_proto=1, x_host=1)
        self.app.secret_key = os.environ.get('SECRET_KEY') or os.urandom(24).hex()
        self.master_password = None
        self.wallet = None
        self.server = None

        # Set session cookie attributes for iframe/Chrome compatibility
        self.app.config['SESSION_COOKIE_SAMESITE'] = 'None'
        self.app.config['SESSION_COOKIE_SECURE'] = True        

        # Configure CORS
        CORS(self.app, resources={
            r"/api/*": {
                "origins": ["https://wallet.sterlingx.io", "https://sterlingx.io"],
                "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                "allow_headers": ["Content-Type", "Authorization"]
            }
        })
        
        # Load environment variables
        load_dotenv('.env.development')
        
        # Get SMTP settings from environment variables
        self.smtp_user = os.getenv('SMTP_USER')
        self.smtp_password = os.getenv('SMTP_PASSWORD')
        self.smtp_host = os.getenv('SMTP_HOST', 'smtp.gmail.com')
        self.smtp_port = int(os.getenv('SMTP_PORT', '587'))
        
        # Log SMTP configuration (without password)
        logger.info(f"SMTP Configuration loaded:")
        logger.info(f"SMTP Host: {self.smtp_host}")
        logger.info(f"SMTP Port: {self.smtp_port}")
        logger.info(f"SMTP User: {self.smtp_user}")
        logger.info("SMTP Password: [REDACTED]")
        
        # Get the home directory and create .sterlingx directory if it doesn't exist
        home_dir = os.path.expanduser("~")
        wallet_dir = os.path.join(home_dir, ".sterlingx")
        self.wallet_file = os.path.join(wallet_dir, "wallets.json")
        
        # Create .sterlingx directory and subdirectories if they don't exist
        os.makedirs(wallet_dir, exist_ok=True)
        os.makedirs(os.path.join(wallet_dir, "templates"), exist_ok=True)
        os.makedirs(os.path.join(wallet_dir, "static/images"), exist_ok=True)
        
        # Get the AppImage directory
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        app_share_dir = os.path.join(app_dir, "usr", "share", "sterlingx")
        
        # Copy template files from AppImage to user's home directory if they don't exist
        if os.path.exists(app_share_dir):
            if not os.path.exists(os.path.join(wallet_dir, "templates", "index.html")):
                shutil.copytree(os.path.join(app_share_dir, "templates"), 
                              os.path.join(wallet_dir, "templates"), 
                              dirs_exist_ok=True)
            if not os.path.exists(os.path.join(wallet_dir, "static", "images", "logo.png")):
                shutil.copytree(os.path.join(app_share_dir, "static"), 
                              os.path.join(wallet_dir, "static"), 
                              dirs_exist_ok=True)
        
        # Don't initialize LightWallet here - it will be initialized after password is set
        self.app.config['wallet'] = None

        # Force Flask to use HTTPS and correct host for redirects
        self.app.config['PREFERRED_URL_SCHEME'] = 'https'
        self.app.config['SERVER_NAME'] = 'wallet.sterlingx.io'
                
        self.setup_routes()
        self.setup_static_files()
        # Add global no-cache headers to all responses
        @self.app.after_request
        def add_no_cache_headers(response):
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, proxy-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
            return response

    def generate_reset_token(self, user_id):
        """Generate a secure reset token"""
        token = secrets.token_urlsafe(32)
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        
        # Store token in database
        db_session = DBSession()
        try:
            user = db_session.query(User).filter_by(id=user_id).first()
            if user:
                user.reset_token = token
                user.reset_token_expiry = expiry
                db_session.commit()
                return token
        finally:
            db_session.close()
        return None

    def verify_reset_token(self, token):
        """Verify a reset token and return the user if valid"""
        db_session = DBSession()
        try:
            user = db_session.query(User).filter_by(reset_token=token).first()
            if user and user.reset_token_expiry:
                # Convert naive datetime to UTC if needed
                if user.reset_token_expiry.tzinfo is None:
                    user.reset_token_expiry = user.reset_token_expiry.replace(tzinfo=timezone.utc)
                if user.reset_token_expiry > datetime.now(timezone.utc):
                    return user, db_session  # Return both user and session
        except Exception as e:
            logger.error(f"Error verifying reset token: {str(e)}")
            db_session.close()
            return None, None
        db_session.close()
        return None, None

    def setup_static_files(self):
        """Setup static files for the web interface"""
        @self.app.route('/static/<path:path>')
        def serve_static(path):
            return send_from_directory(os.path.join(os.path.expanduser("~"), ".sterlingx", "static"), path)

    def setup_routes(self):
        """Setup routes for the web interface"""
        @self.app.route('/')
        def index():
            if 'user_id' not in session:
                return redirect(url_for('login'))
            return render_template('index.html')

        @self.app.route('/login', methods=['GET', 'POST'])
        def login():
            if request.method == 'GET':
                return render_template('login.html')
            
            # Handle both JSON and form data
            if request.is_json:
                data = request.get_json()
                username = data.get('username')
                password = data.get('password')
            else:
                username = request.form.get('username')
                password = request.form.get('password')
            
            if not username or not password:
                return jsonify({'status': 'error', 'message': 'Username and password are required'}), 400
            
            # Add debug logging
            logger.info(f"Login attempt for user: {username}")
            
            db_session = DBSession()
            try:
                user = db_session.query(User).filter_by(username=username).first()
                if user:
                    logger.info(f"Found user: {user.username}")
                    logger.info(f"Stored password hash: {user.password_hash}")
                    
                    # Verify password using bcrypt
                    if bcrypt.checkpw(password.encode('utf-8'), user.password_hash.encode('utf-8')):
                        logger.info("Password verification successful")
                        session['user_id'] = user.id
                        
                        # Initialize wallet for the user
                        try:
                            # Get user's wallets from database
                            self.wallet = LightWallet(user_id=user.id)
                            self.app.config['wallet'] = self.wallet
                            return jsonify({'status': 'success', 'message': 'Login successful'})
                        except Exception as e:
                            logger.error(f"Error initializing wallet: {str(e)}")
                            return jsonify({'status': 'error', 'message': 'Failed to initialize wallet'}), 500
                    else:
                        logger.info("Password verification failed")
                        return jsonify({'status': 'error', 'message': 'Invalid username or password'}), 401
                else:
                    logger.info(f"User not found: {username}")
                    return jsonify({'status': 'error', 'message': 'Invalid username or password'}), 401
            finally:
                db_session.close()

        @self.app.route('/signup', methods=['GET', 'POST'])
        def signup():
            if request.method == 'GET':
                return render_template('signup.html')
            
            try:
                if request.is_json:
                    data = request.get_json()
                    username = data.get('username')
                    email = data.get('email')
                    password = data.get('password')
                else:
                    username = request.form.get('username')
                    email = request.form.get('email')
                    password = request.form.get('password')
                
                if not all([username, email, password]):
                    return jsonify({
                        'status': 'error',
                        'message': 'Missing required fields'
                    }), 400
                
                user_id = register_user(username, email, password)
                return jsonify({
                    'status': 'success',
                    'message': 'User registered successfully'
                })
            except Exception as e:
                self.app.logger.error(f"Error during signup: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 400

        @self.app.route('/logout')
        def logout():
            session.clear()
            return redirect(url_for('login'))

        @self.app.route('/api/wallets', methods=['GET'])
        @login_required
        def get_wallets():
            """Get all wallets for the current user."""
            try:
                db_session = DBSession()
                user = db_session.query(User).filter_by(id=session['user_id']).first()
                
                # Load wallets from database into LightWallet instance
                self.wallet.wallets = {}
                for wallet in user.wallets:
                    wallet_data = json.loads(wallet.wallet_data)
                    self.wallet.wallets[wallet_data['name']] = {
                        'private_key': wallet_data.get('private_key'),
                        'address': wallet_data['address'],
                        'name': wallet_data['name']
                    }
                
                # Refresh balances for all wallets
                wallets_data = self.wallet.force_refresh_balances()
                
                return jsonify({
                    'status': 'success',
                    'wallets': wallets_data
                })
            except Exception as e:
                logging.error(f"Error in get_wallets: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 500
            finally:
                db_session.close()

        @self.app.route('/api/wallets', methods=['POST'])
        @login_required
        def create_wallet():
            db_session = None
            try:
                data = request.get_json()
                wallet_name = data.get('name')
                
                if not wallet_name:
                    return jsonify({'status': 'error', 'message': 'Wallet name is required'}), 400
                
                # Create new wallet directly
                wallet = Wallet()
                wallet.name = wallet_name
                
                # Save wallet to database
                db_session = DBSession()
                user_wallet = UserWallet(
                    user_id=session['user_id'],
                    wallet_data=json.dumps({
                        'address': wallet.address,
                        'name': wallet.name,
                        'private_key': wallet.private_key.to_string().hex(),
                        'balance': 0
                    })
                )
                db_session.add(user_wallet)
                db_session.commit()
                
                # Add to LightWallet instance
                self.wallet.wallets[wallet_name] = {
                    'private_key': wallet.private_key.to_string().hex(),
                    'address': wallet.address,
                    'name': wallet.name
                }
                
                return jsonify({
                    'status': 'success',
                    'message': 'Wallet created successfully',
                    'wallet': {
                        'address': wallet.address,
                        'name': wallet.name
                    }
                })
            except Exception as e:
                logger.error(f"Error creating wallet: {str(e)}")
                if db_session:
                    db_session.rollback()
                return jsonify({'status': 'error', 'message': str(e)}), 500
            finally:
                if db_session:
                    db_session.close()

        @self.app.route('/api/wallets/import', methods=['POST'])
        @login_required
        def import_wallet():
            """Import a wallet using a private key"""
            db_session = None
            try:
                if not request.is_json:
                    return jsonify({'status': 'error', 'message': 'Request must be JSON'}), 400
                    
                data = request.get_json()
                name = data.get('name')
                private_key = data.get('private_key')
                
                if not name or not private_key:
                    return jsonify({'status': 'error', 'message': 'Wallet name and private key are required'}), 400
                    
                # Create wallet from private key directly
                wallet = Wallet.from_private_key(private_key)
                wallet.name = name
                
                # Save wallet to database
                db_session = DBSession()
                user_wallet = UserWallet(
                    user_id=session['user_id'],
                    wallet_data=json.dumps({
                        'address': wallet.address,
                        'name': wallet.name,
                        'private_key': private_key,
                        'balance': 0
                    })
                )
                db_session.add(user_wallet)
                db_session.commit()
                
                # Add to LightWallet instance
                self.wallet.wallets[name] = {
                    'private_key': private_key,
                    'address': wallet.address,
                    'name': wallet.name
                }
                
                return jsonify({
                    'status': 'success',
                    'message': 'Wallet imported successfully',
                    'wallet': {
                        'address': wallet.address,
                        'name': wallet.name
                    }
                })
            except Exception as e:
                logger.error(f"Error importing wallet: {e}")
                if db_session:
                    db_session.rollback()
                return jsonify({'status': 'error', 'message': str(e)}), 500
            finally:
                if db_session:
                    db_session.close()

        @self.app.route('/api/wallets/<address>', methods=['DELETE'])
        @login_required
        def delete_wallet(address):
            """Delete a wallet"""
            db_session = None
            try:
                db_session = DBSession()
                
                # Find the wallet with matching address
                wallet = None
                user_wallets = db_session.query(UserWallet).filter(
                    UserWallet.user_id == session['user_id']
                ).all()
                
                for w in user_wallets:
                    wallet_data = json.loads(w.wallet_data)
                    if wallet_data.get('address') == address:
                        wallet = w
                        break
                
                if not wallet:
                    return jsonify({
                        'status': 'error',
                        'message': 'Wallet not found'
                    }), 404
                
                # Get wallet data before deleting
                wallet_data = json.loads(wallet.wallet_data)
                
                # Delete from database first
                db_session.delete(wallet)
                db_session.commit()
                
                # Then remove from LightWallet instance using address
                for name, w_data in list(self.wallet.wallets.items()):
                    if w_data.get('address') == address:
                        del self.wallet.wallets[name]
                        break
                
                return jsonify({
                    'status': 'success',
                    'message': 'Wallet deleted successfully'
                })
                
            except Exception as e:
                logger.error(f"Error deleting wallet: {str(e)}")
                if db_session:
                    db_session.rollback()
                return jsonify({
                    'status': 'error',
                    'message': f'Failed to delete wallet: {str(e)}'
                }), 500
            finally:
                if db_session:
                    db_session.close()

        @self.app.route('/api/wallets/<address>/private-key', methods=['POST'])
        @login_required
        def get_private_key(address):
            try:
                if not self.wallet:
                    return jsonify({'status': 'error', 'message': 'Wallet not initialized'}), 400

                private_key = self.wallet.get_private_key(address)
                
                if private_key:
                    return jsonify({
                        'status': 'success',
                        'data': {
                            'private_key': private_key
                        }
                    })
                else:
                    return jsonify({'status': 'error', 'message': 'Private key not found'}), 404
                    
            except Exception as e:
                logger.error(f"Error getting private key: {e}")
                return jsonify({'status': 'error', 'message': str(e)}), 500

        @self.app.route('/api/balance/<address>')
        def get_balance(address):
            try:
                from light_wallet import LightWallet
                wallet = LightWallet(master_password=None)
                balance = wallet.get_balance(address)
                return jsonify({
                    'status': 'success',
                    'data': {
                        'balance': balance
                    }
                })
            except Exception as e:
                logger.error(f"Error getting balance: {str(e)}")
                return jsonify({'status': 'error', 'message': str(e)}), 500

        @self.app.route('/api/utxos/<address>')
        def get_utxos(address):
            try:
                utxos = self.wallet.get_utxos(address)
                return jsonify({"utxos": [utxo.to_dict() for utxo in utxos]})
            except Exception as e:
                logger.error(f"Error getting UTXOs: {e}")
                return jsonify({"error": str(e)}), 500

        @self.app.route('/api/transactions/<address>')
        def get_transactions(address):
            try:
                transactions = self.wallet.get_transaction_history(address)
                return jsonify({
                    'status': 'success',
                    'transactions': transactions
                })
            except Exception as e:
                logger.error(f"Error getting transactions: {str(e)}")
                return jsonify({'status': 'error', 'message': str(e)}), 500

        @self.app.route('/api/transactions', methods=['POST'])
        def send_transaction():
            try:
                data = request.get_json()
                sender_address = data.get('sender_address')
                receiver_address = data.get('receiver_address')
                amount = data.get('amount')
                fee = data.get('fee', 0.001)
                private_key = data.get('private_key')

                # Use self.wallet if available, otherwise create a temporary LightWallet from private_key
                wallet_obj = self.wallet
                if wallet_obj is None and private_key:
                    from light_wallet import LightWallet
                    from Wallet import Wallet
                    wallet_obj = LightWallet(master_password=None)
                    temp_wallet = Wallet.from_private_key(private_key)
                    wallet_obj.wallets = {
                        'temp': {
                            'private_key': private_key,
                            'address': temp_wallet.address,
                            'name': 'temp'
                        }
                    }

                if wallet_obj is None:
                    return jsonify({'error': 'Wallet not initialized and no private key provided'}), 400

                # Get sender's balance
                balance = wallet_obj.get_balance(sender_address)
                logger.info(f"Sender balance: {balance}")

                if balance < amount + fee:
                    logger.error(f"Insufficient balance: {balance} < {amount + fee}")
                    return jsonify({'error': 'Insufficient balance'}), 400

                # Get UTXOs for the sender
                utxos = wallet_obj.get_utxos(sender_address)
                if not utxos:
                    logger.error("No UTXOs available for sender")
                    return jsonify({'error': 'No UTXOs available'}), 400

                logger.info(f"Found {len(utxos)} UTXOs for sender")

                # Create transaction
                transaction = {
                    'inputs': [],
                    'outputs': [
                        {
                            'address': receiver_address,
                            'amount': amount
                        },
                        {
                            'address': sender_address,
                            'amount': balance - amount - fee
                        }
                    ],
                    'fee': fee,
                    'timestamp': int(time.time()),
                    'nonce': 1,  # TODO: Implement proper nonce tracking
                    'network_id': 'mainnet',
                    'chain_id': '1',
                    'rbf': False,
                    'rbf_attempt': 0,
                    'sender_address': sender_address,
                    'receiver': receiver_address,
                    'amount': amount
                }

                # Create transaction inputs
                for utxo in utxos:
                    transaction['inputs'].append({
                        'txid': utxo['txid'],
                        'output_index': utxo['index'],
                        'amount': utxo['amount'],
                        'address': utxo['address']
                    })

                # Calculate transaction ID
                tx_string = f"{transaction['network_id']}{transaction['chain_id']}{transaction['sender_address']}{receiver_address}{amount}{fee}{transaction['timestamp']}{transaction['nonce']}{json.dumps(transaction['inputs'], sort_keys=True)}"
                transaction['txid'] = hashlib.sha256(tx_string.encode()).hexdigest()

                # Get the sender's wallet to sign the transaction
                sender_wallet = wallet_obj.get_wallet_by_address(sender_address)
                if not sender_wallet:
                    logger.error(f"Could not find wallet for address {sender_address}")
                    return jsonify({'error': 'Could not find sender wallet'}), 400

                # Sign the transaction
                signature = sender_wallet.sign_transaction(transaction)
                if not signature:
                    logger.error("Failed to sign transaction")
                    return jsonify({'error': 'Failed to sign transaction'}), 500

                transaction['signature'] = signature
                transaction['public_key'] = sender_wallet.public_key.to_string().hex()

                logger.info(f"Created transaction with {len(transaction['inputs'])} inputs and {len(transaction['outputs'])} outputs")

                # Send transaction
                if wallet_obj.send_transaction(transaction):
                    logger.info("Transaction sent successfully")
                    return jsonify({'status': 'success'}), 200
                else:
                    logger.error("Failed to send transaction")
                    return jsonify({'error': 'Failed to send transaction'}), 500

            except Exception as e:
                logger.error(f"Error sending transaction: {str(e)}")
                return jsonify({'error': str(e)}), 500

        @self.app.route('/api/wallets/backup', methods=['GET'])
        def backup_wallets():
            try:
                return send_from_directory(
                    os.path.dirname(wallet_file),
                    os.path.basename(wallet_file),
                    as_attachment=True
                )
            except Exception as e:
                logger.error(f"Error backing up wallets: {str(e)}")
                return jsonify({'error': 'Failed to backup wallets'}), 500

        @self.app.route('/api/wallets/restore', methods=['POST'])
        def restore_wallets():
            try:
                if 'file' not in request.files:
                    return jsonify({'error': 'No file provided'}), 400
                
                file = request.files['file']
                if file.filename == '':
                    return jsonify({'error': 'No file selected'}), 400
                
                if file and file.filename.endswith('.json'):
                    # Save the uploaded file temporarily
                    temp_path = os.path.join(tempfile.gettempdir(), 'wallets_restore.json')
                    file.save(temp_path)
                    
                    # Validate the JSON file
                    with open(temp_path, 'r') as f:
                        try:
                            json.load(f)
                        except json.JSONDecodeError:
                            os.remove(temp_path)
                            return jsonify({'error': 'Invalid JSON file'}), 400
                    
                    # Backup the current wallets file
                    backup_path = os.path.join(wallet_dir, 'wallets.json.backup')
                    if os.path.exists(wallet_file):
                        shutil.copy2(wallet_file, backup_path)
                    
                    # Move the new file to the correct location
                    shutil.move(temp_path, wallet_file)
                    
                    # Reload the wallet
                    self.wallet._load_wallets()
                    
                    return jsonify({'message': 'Wallets restored successfully'})
                else:
                    return jsonify({'error': 'Invalid file type'}), 400
            except Exception as e:
                logger.error(f"Error restoring wallets: {str(e)}")
                # Restore from backup if available
                if os.path.exists(backup_path):
                    shutil.move(backup_path, wallet_file)
                    self.wallet._load_wallets()
                return jsonify({'error': 'Failed to restore wallets'}), 500

        @self.app.route('/api/refresh-balances', methods=['POST'])
        @login_required
        def refresh_balances():
            try:
                if not self.wallet:
                    return jsonify({'status': 'error', 'message': 'Wallet not initialized'}), 400
                
                # Get regular wallet balances
                wallets_data = self.wallet.force_refresh_balances()
                
                # Get and update staking wallet balance
                db_session = DBSession()
                try:
                    user = db_session.query(User).filter_by(id=session['user_id']).first()
                    staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                    
                    if staking_wallet:
                        # Get current balance
                        balance = self.wallet.get_balance(staking_wallet.wallet_address)
                        
                        # Update staking wallet record
                        staking_wallet.total_staked = balance
                        db_session.commit()
                        
                        # Add staking wallet to response
                        wallets_data.append({
                            'name': f"Staking Wallet {user.id}",
                            'address': staking_wallet.wallet_address,
                            'balance': balance,
                            'is_staking': True
                        })
                finally:
                    db_session.close()
                
                return jsonify({
                    'status': 'success',
                    'wallets': wallets_data
                })
            except Exception as e:
                logger.error(f"Error refreshing balances: {str(e)}")
                return jsonify({'status': 'error', 'message': str(e)}), 500

        @self.app.route('/api/set-password', methods=['POST'])
        def set_password():
            try:
                data = request.get_json()
                if not data or 'password' not in data:
                    return jsonify({'error': 'Password is required'}), 400

                password = data['password']
                
                # If this is the first time setting a password
                if not os.path.exists(self.wallet_file):
                    self.wallet = LightWallet(master_password=password, wallet_file=self.wallet_file)
                    return jsonify({'success': True})
                
                # If we're verifying an existing password
                try:
                    self.wallet = LightWallet(master_password=password, wallet_file=self.wallet_file)
                    return jsonify({'success': True})
                except Exception as e:
                    logger.error(f"Error verifying password: {e}")
                    return jsonify({'error': 'Invalid password'}), 401
                    
            except Exception as e:
                logger.error(f"Error setting password: {e}")
                return jsonify({'error': str(e)}), 500

        @self.app.route('/api/auth-status', methods=['POST'])
        def check_auth():
            if 'user_id' not in session:
                return jsonify({
                    'type': 'AUTH_STATUS',
                    'email': None
                })
            
            try:
                db_session = DBSession()
                user = db_session.query(User).filter_by(id=session['user_id']).first()
                if user:
                    return jsonify({
                        'type': 'AUTH_STATUS',
                        'email': user.email
                    })
                else:
                    return jsonify({
                        'type': 'AUTH_STATUS',
                        'email': None
                    })
            except Exception as e:
                logger.error(f"Error checking auth status: {str(e)}")
                return jsonify({
                    'type': 'AUTH_STATUS',
                    'email': None
                })
            finally:
                db_session.close()

        @self.app.route('/api/staking/wallet', methods=['GET'])
        @login_required
        def get_staking_wallet():
            """Get the staking wallet for the current user"""
            try:
                db_session = DBSession()
                user = db_session.query(User).filter_by(id=session.get('user_id')).first()
                
                if not user:
                    return jsonify({
                        'status': 'error',
                        'message': 'User not found'
                    }), 404
                
                # Get or create staking wallet
                staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                
                if not staking_wallet:
                    # Create new staking wallet using LightWallet's method
                    try:
                        wallet = self.wallet.create_staking_wallet(user.id)
                        # Get the staking wallet that was just created
                        staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                        if not staking_wallet:
                            return jsonify({
                                'status': 'error',
                                'message': 'Failed to create staking wallet'
                            }), 500
                    except Exception as e:
                        logger.error(f"Error creating staking wallet: {str(e)}")
                        return jsonify({
                            'status': 'error',
                            'message': str(e)
                        }), 500
                
                # Get current balance
                balance = self.wallet.get_balance(staking_wallet.wallet_address)
                
                # Update total_staked with current balance
                staking_wallet.total_staked = balance
                db_session.commit()
                
                logger.info(f"Current balance: {balance}")
                logger.info(f"Start date before check: {staking_wallet.start_date}")
                
                # Get global start date if not set for this wallet
                if not staking_wallet.start_date:
                    logger.info("No start date set, checking global settings")
                    global_start_date = db_session.query(GlobalSettings).filter_by(key='staking_start_date').first()
                    if global_start_date:
                        try:
                            # Handle both Z and +00:00 timezone formats
                            date_str = global_start_date.value
                            if date_str.endswith('Z'):
                                date_str = date_str[:-1] + '+00:00'
                            staking_wallet.start_date = datetime.fromisoformat(date_str)
                            db_session.commit()
                            logger.info(f"Set start date from global settings: {staking_wallet.start_date}")
                        except ValueError as e:
                            logger.error(f"Error parsing start date: {str(e)}")
                            return jsonify({
                                'status': 'error',
                                'message': f'Invalid start date format: {str(e)}'
                            }), 400
                    else:
                        # If no global start date, set to current time
                        logger.info("No global start date found, setting to current time")
                        staking_wallet.start_date = datetime.now(timezone.utc)
                        db_session.commit()
                
                logger.info(f"Start date after check: {staking_wallet.start_date}")
                
                # Calculate maximum withdrawal amount
                max_withdrawal = 0
                days_passed = 0
                if staking_wallet.start_date:
                    current_time = datetime.now(timezone.utc)
                    start_date = staking_wallet.start_date
                    
                    # Handle string or naive datetime
                    if isinstance(start_date, str):
                        if start_date.endswith('Z'):
                            start_date = start_date[:-1] + '+00:00'
                        start_date = datetime.fromisoformat(start_date)
                    elif start_date.tzinfo is None:
                        start_date = start_date.replace(tzinfo=timezone.utc)
                    
                    days_passed = (current_time - start_date).days
                    logger.info(f"Days passed: {days_passed}, Current balance: {balance}")
                    
                    if days_passed >= 1800:
                        # After 1800 days, all funds are available
                        max_withdrawal = balance
                        logger.info(f"Full withdrawal available: {max_withdrawal}")
                    else:
                        # Calculate base withdrawal amount (1/60th of total staked)
                        base_withdrawal = balance / 60
                        logger.info(f"Base withdrawal (1/60th): {base_withdrawal}")
                        
                        # Calculate available withdrawal for current period
                        if staking_wallet.last_withdrawal_date:
                            last_withdrawal = staking_wallet.last_withdrawal_date
                            if isinstance(last_withdrawal, str):
                                if last_withdrawal.endswith('Z'):
                                    last_withdrawal = last_withdrawal[:-1] + '+00:00'
                                last_withdrawal = datetime.fromisoformat(last_withdrawal)
                            elif last_withdrawal.tzinfo is None:
                                last_withdrawal = last_withdrawal.replace(tzinfo=timezone.utc)
                            
                            time_since_last_withdrawal = current_time - last_withdrawal
                            logger.info(f"Days since last withdrawal: {time_since_last_withdrawal.days}")
                            
                            if time_since_last_withdrawal.days < 30:
                                # Calculate how much has been withdrawn in current period
                                current_period_withdrawals = staking_wallet.withdrawal_amount or 0
                                max_withdrawal = base_withdrawal - current_period_withdrawals
                                logger.info(f"Current period withdrawals: {current_period_withdrawals}, Max withdrawal: {max_withdrawal}")
                            else:
                                # New 30-day period
                                max_withdrawal = base_withdrawal
                                # Reset withdrawal amount since it's a new period
                                staking_wallet.withdrawal_amount = 0
                                db_session.commit()
                                logger.info(f"New period, max withdrawal: {max_withdrawal}")
                        else:
                            # First withdrawal
                            max_withdrawal = base_withdrawal
                            logger.info(f"First withdrawal, max withdrawal: {max_withdrawal}")
                else:
                    logger.error("No start date set after all checks!")
                
                # Ensure max_withdrawal is never negative
                max_withdrawal = max(0, max_withdrawal)
                logger.info(f"Final max withdrawal: {max_withdrawal}")
                
                return jsonify({
                    'status': 'success',
                    'data': {
                        'address': staking_wallet.wallet_address,
                        'total_staked': balance,
                        'current_balance': balance,
                        'last_withdrawal_date': staking_wallet.last_withdrawal_date.isoformat() if staking_wallet.last_withdrawal_date else None,
                        'withdrawal_amount': staking_wallet.withdrawal_amount or 0,
                        'start_date': staking_wallet.start_date.isoformat() if staking_wallet.start_date else None,
                        'max_withdrawal': max_withdrawal,
                        'days_remaining': max(0, 1800 - days_passed) if staking_wallet.start_date else None
                    }
                })
            except Exception as e:
                logger.error(f"Error getting staking wallet: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 500
            finally:
                db_session.close()

        @self.app.route('/api/staking/withdraw', methods=['POST'])
        @login_required
        def withdraw_from_staking():
            """Withdraw from staking wallet"""
            try:
                data = request.get_json()
                amount = float(data.get('amount'))
                destination_address = data.get('destination_address')
                
                if not amount or not destination_address:
                    return jsonify({
                        'status': 'error',
                        'message': 'Amount and destination address are required'
                    }), 400
                
                db_session = DBSession()
                user = db_session.query(User).filter_by(id=session['user_id']).first()
                staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                
                if not staking_wallet:
                    return jsonify({
                        'status': 'error',
                        'message': 'Staking wallet not found'
                    }), 404
                
                current_time = datetime.now(timezone.utc)
                
                # Check if 1800 days have passed since start date
                if staking_wallet.start_date:
                    if isinstance(staking_wallet.start_date, str):
                        # If it's a string, parse it properly
                        if staking_wallet.start_date.endswith('Z'):
                            staking_wallet.start_date = staking_wallet.start_date.replace('Z', '+00:00')
                        staking_wallet.start_date = datetime.fromisoformat(staking_wallet.start_date)
                    elif staking_wallet.start_date.tzinfo is None:
                        # If naive datetime, assume UTC
                        staking_wallet.start_date = staking_wallet.start_date.replace(tzinfo=timezone.utc)
                    
                    days_passed = (current_time - staking_wallet.start_date).days
                    if days_passed >= 1800:
                        # After 1800 days, all funds are available
                        if amount > staking_wallet.total_staked:
                            return jsonify({
                                'status': 'error',
                                'message': f'Amount exceeds total staked amount of {staking_wallet.total_staked} STX'
                            }), 400
                    else:
                        # Calculate maximum withdrawal amount (1/60th of total staked per 30 days)
                        max_withdrawal = staking_wallet.total_staked / 60
                        
                        # Calculate available withdrawal amount for current 30-day period
                        if staking_wallet.last_withdrawal_date:
                            if isinstance(staking_wallet.last_withdrawal_date, str):
                                if staking_wallet.last_withdrawal_date.endswith('Z'):
                                    staking_wallet.last_withdrawal_date = staking_wallet.last_withdrawal_date.replace('Z', '+00:00')
                                staking_wallet.last_withdrawal_date = datetime.fromisoformat(staking_wallet.last_withdrawal_date)
                            elif staking_wallet.last_withdrawal_date.tzinfo is None:
                                staking_wallet.last_withdrawal_date = staking_wallet.last_withdrawal_date.replace(tzinfo=timezone.utc)
                            
                            time_since_last_withdrawal = current_time - staking_wallet.last_withdrawal_date
                            if time_since_last_withdrawal.days < 30:
                                # Calculate how much has been withdrawn in current period
                                current_period_withdrawals = staking_wallet.withdrawal_amount or 0
                                available_withdrawal = max_withdrawal - current_period_withdrawals
                                
                                if amount > available_withdrawal:
                                    return jsonify({
                                        'status': 'error',
                                        'message': f'Maximum withdrawal amount for current period is {available_withdrawal} STX'
                                    }), 400
                        else:
                            # First withdrawal in a period
                            if amount > max_withdrawal:
                                return jsonify({
                                    'status': 'error',
                                    'message': f'Maximum withdrawal amount is {max_withdrawal} STX per 30 days'
                                }), 400
                
                # Perform withdrawal
                success = self.wallet.withdraw_from_staking(user.id, amount, destination_address)
                
                if success:
                    # Update staking wallet record
                    staking_wallet.last_withdrawal_date = current_time
                    staking_wallet.withdrawal_amount = (staking_wallet.withdrawal_amount or 0) + amount
                    staking_wallet.total_staked -= amount
                    db_session.commit()
                    
                    return jsonify({
                        'status': 'success',
                        'message': 'Withdrawal successful'
                    })
                else:
                    return jsonify({
                        'status': 'error',
                        'message': 'Withdrawal failed'
                    }), 500
            except Exception as e:
                logger.error(f"Error withdrawing from staking: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 500
            finally:
                db_session.close()

        @self.app.route('/api/staking/deposit', methods=['POST'])
        @login_required
        def deposit_to_staking():
            """Deposit to staking wallet"""
            try:
                data = request.get_json()
                amount = float(data.get('amount'))
                sender_address = data.get('sender_address')
                
                if not amount or not sender_address:
                    return jsonify({
                        'status': 'error',
                        'message': 'Amount and sender address are required'
                    }), 400
                
                db_session = DBSession()
                try:
                    user = db_session.query(User).filter_by(id=session['user_id']).first()
                    staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                    
                    if not staking_wallet:
                        return jsonify({
                            'status': 'error',
                            'message': 'Staking wallet not found'
                        }), 404
                    
                    # Get sender's balance
                    balance = self.wallet.get_balance(sender_address)
                    if balance < amount:
                        return jsonify({
                            'status': 'error',
                            'message': 'Insufficient balance'
                        }), 400
                    
                    # Create transaction to staking wallet
                    transaction = {
                        'inputs': [],
                        'outputs': [
                            {
                                'address': staking_wallet.wallet_address,
                                'amount': amount
                            },
                            {
                                'address': sender_address,
                                'amount': balance - amount - 0.001  # Subtract fee
                            }
                        ],
                        'fee': 0.001,
                        'timestamp': int(time.time()),
                        'nonce': 1,
                        'network_id': 'mainnet',
                        'chain_id': '1',
                        'rbf': False,
                        'rbf_attempt': 0,
                        'sender_address': sender_address,
                        'receiver': staking_wallet.wallet_address,
                        'amount': amount
                    }
                    
                    # Get UTXOs for the sender
                    utxos = self.wallet.get_utxos(sender_address)
                    if not utxos:
                        return jsonify({
                            'status': 'error',
                            'message': 'No UTXOs available'
                        }), 400
                    
                    # Create transaction inputs
                    for utxo in utxos:
                        transaction['inputs'].append({
                            'txid': utxo['txid'],
                            'output_index': utxo['index'],
                            'amount': utxo['amount'],
                            'address': utxo['address']
                        })
                    
                    # Calculate transaction ID
                    tx_string = f"{transaction['network_id']}{transaction['chain_id']}{transaction['sender_address']}{staking_wallet.wallet_address}{amount}{transaction['fee']}{transaction['timestamp']}{transaction['nonce']}{json.dumps(transaction['inputs'], sort_keys=True)}"
                    transaction['txid'] = hashlib.sha256(tx_string.encode()).hexdigest()
                    
                    # Get the sender's wallet to sign the transaction
                    sender_wallet = self.wallet.get_wallet_by_address(sender_address)
                    if not sender_wallet:
                        return jsonify({
                            'status': 'error',
                            'message': 'Could not find sender wallet'
                        }), 400
                    
                    # Sign the transaction
                    signature = sender_wallet.sign_transaction(transaction)
                    if not signature:
                        return jsonify({
                            'status': 'error',
                            'message': 'Failed to sign transaction'
                        }), 500
                    
                    transaction['signature'] = signature
                    transaction['public_key'] = sender_wallet.public_key.to_string().hex()
                    
                    # Send transaction
                    if self.wallet.send_transaction(transaction):
                        # Update staking wallet record
                        staking_wallet.total_staked += amount
                        db_session.commit()
                        
                        return jsonify({
                            'status': 'success',
                            'message': 'Deposit successful',
                            'data': {
                                'balance': balance - amount - 0.001
                            }
                        })
                    else:
                        return jsonify({
                            'status': 'error',
                            'message': 'Failed to send transaction'
                        }), 500
                        
                finally:
                    db_session.close()
                    
            except Exception as e:
                logger.error(f"Error depositing to staking: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 500

        @self.app.route('/api/staking/set-start-date', methods=['POST'])
        @login_required
        def set_staking_start_date():
            """Set the start date for staking"""
            try:
                data = request.get_json()
                start_date = data.get('start_date')
                
                if not start_date:
                    return jsonify({
                        'status': 'error',
                        'message': 'Start date is required'
                    }), 400
                
                try:
                    start_date = datetime.fromisoformat(start_date.replace('Z', '+00:00'))
                except ValueError:
                    return jsonify({
                        'status': 'error',
                        'message': 'Invalid date format. Use ISO format (YYYY-MM-DDTHH:MM:SSZ)'
                    }), 400
                
                db_session = DBSession()
                user = db_session.query(User).filter_by(id=session['user_id']).first()
                staking_wallet = db_session.query(StakingWallet).filter_by(user_id=user.id).first()
                
                if not staking_wallet:
                    return jsonify({
                        'status': 'error',
                        'message': 'Staking wallet not found'
                    }), 404
                
                # Update start date
                staking_wallet.start_date = start_date
                db_session.commit()
                
                return jsonify({
                    'status': 'success',
                    'message': 'Start date set successfully',
                    'data': {
                        'start_date': start_date.isoformat(),
                        'days_remaining': 1800 - (datetime.utcnow() - start_date).days if (datetime.utcnow() - start_date).days < 1800 else 0
                    }
                })
            except Exception as e:
                logger.error(f"Error setting staking start date: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': str(e)
                }), 500
            finally:
                db_session.close()

        @self.app.route('/forgot-password', methods=['GET', 'POST'])
        def forgot_password():
            if request.method == 'GET':
                return render_template('forgot_password.html')
            
            try:
                data = request.get_json()
                email = data.get('email')
                
                if not email:
                    return jsonify({
                        'status': 'error',
                        'message': 'Email is required'
                    }), 400
                
                # Validate SMTP settings
                if not self.smtp_user or not self.smtp_password:
                    logger.error("SMTP settings not configured. Please check .env.development file")
                    return jsonify({
                        'status': 'error',
                        'message': 'Email service not configured. Please contact support.'
                    }), 500
                
                # Find user by email
                db_session = DBSession()
                user = db_session.query(User).filter_by(email=email).first()
                
                if not user:
                    return jsonify({
                        'status': 'error',
                        'message': 'No account found with this email address'
                    }), 404
                
                # Generate reset token
                reset_token = self.generate_reset_token(user.id)
                if not reset_token:
                    return jsonify({
                        'status': 'error',
                        'message': 'Failed to generate reset token'
                    }), 500
                
                # Send email with reset link
                try:
                    msg = MIMEMultipart()
                    msg['From'] = os.getenv('SMTP_FROM', self.smtp_user)
                    msg['To'] = email
                    msg['Subject'] = 'Reset Your SterlingX Wallet Password'
                    
                    reset_link = f"https://wallet.sterlingx.io/reset-password/{reset_token}"
                    
                    body = f"""
                    Hello {user.username},
                    
                    You have requested to reset your SterlingX Wallet password.
                    
                    Click the link below to reset your password:
                    {reset_link}
                    
                    This link will expire in 1 hour.
                    
                    If you did not request this password reset, please ignore this email.
                    
                    Best regards,
                    SterlingX Team
                    """
                    
                    msg.attach(MIMEText(body, 'plain'))
                    
                    # Log SMTP connection details (without password)
                    logger.info(f"Attempting to connect to SMTP server: {self.smtp_host}:{self.smtp_port}")
                    logger.info(f"Using SMTP user: {self.smtp_user}")
                    logger.info(f"From address: {msg['From']}")
                    
                    # Connect to SMTP server and send email
                    with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
                        server.set_debuglevel(1)  # Enable debug output
                        server.starttls()
                        server.login(self.smtp_user, self.smtp_password)
                        server.send_message(msg)
                        logger.info(f"Email sent successfully to {email}")
                    
                    return jsonify({
                        'status': 'success',
                        'message': 'Password reset instructions have been sent to your email address'
                    })
                except smtplib.SMTPAuthenticationError as e:
                    logger.error(f"SMTP Authentication Error: {str(e)}")
                    return jsonify({
                        'status': 'error',
                        'message': 'Email service authentication failed. Please contact support.'
                    }), 500
                except smtplib.SMTPException as e:
                    logger.error(f"SMTP Error: {str(e)}")
                    return jsonify({
                        'status': 'error',
                        'message': 'Failed to send email. Please try again later.'
                    }), 500
                except Exception as e:
                    logger.error(f"Unexpected error sending email: {str(e)}")
                    return jsonify({
                        'status': 'error',
                        'message': 'An unexpected error occurred. Please try again later.'
                    }), 500
                finally:
                    db_session.close()
            except Exception as e:
                logger.error(f"Error in forgot password: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': 'An error occurred. Please try again later.'
                }), 500

        @self.app.route('/reset-password/<token>', methods=['GET', 'POST'])
        def reset_password(token):
            if request.method == 'GET':
                # Verify token
                user, db_session = self.verify_reset_token(token)
                if not user:
                    if db_session:
                        db_session.close()
                    return render_template('reset_password.html', error='Invalid or expired reset link')
                db_session.close()
                return render_template('reset_password.html', token=token)
            
            try:
                data = request.get_json()
                new_password = data.get('password')
                
                if not new_password:
                    return jsonify({
                        'status': 'error',
                        'message': 'New password is required'
                    }), 400
                
                # Verify token and get user
                user, db_session = self.verify_reset_token(token)
                if not user:
                    if db_session:
                        db_session.close()
                    return jsonify({
                        'status': 'error',
                        'message': 'Invalid or expired reset link'
                    }), 400
                
                try:
                    # Hash the new password using bcrypt
                    hashed_password = bcrypt.hashpw(new_password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
                    
                    # Log the update attempt
                    logger.info(f"Updating password for user {user.username}")
                    logger.info(f"Old password hash: {user.password_hash}")
                    
                    # Update the password hash
                    user.password_hash = hashed_password
                    
                    # Clear reset token
                    user.reset_token = None
                    user.reset_token_expiry = None
                    
                    # Commit the changes
                    db_session.commit()
                    
                    # Verify the changes were saved
                    db_session.refresh(user)
                    logger.info(f"Password updated successfully for user {user.username}")
                    logger.info(f"New password hash: {user.password_hash}")
                    
                    # Double check the password was updated
                    if user.password_hash != hashed_password:
                        logger.error("Password hash mismatch after update!")
                        db_session.rollback()
                        return jsonify({
                            'status': 'error',
                            'message': 'Failed to update password. Please try again.'
                        }), 500
                    
                    return jsonify({
                        'status': 'success',
                        'message': 'Password has been reset successfully'
                    })
                except Exception as e:
                    logger.error(f"Error updating password: {str(e)}")
                    db_session.rollback()
                    raise
                finally:
                    db_session.close()
            except Exception as e:
                logger.error(f"Error resetting password: {str(e)}")
                return jsonify({
                    'status': 'error',
                    'message': 'An error occurred while resetting your password'
                }), 500

    def set_master_password(self, password):
        """Set the master password and initialize the wallet"""
        try:
            self.master_password = password
            from light_wallet import LightWallet
            self.wallet = LightWallet(master_password=password, wallet_file=self.wallet_file)
            self.app.config['wallet'] = self.wallet
            return True
        except Exception as e:
            logger.error(f"Error setting master password: {e}")
            return False

    def _validate_wallet_name(self, name):
        """Validate wallet name format"""
        logger.debug(f"Validating wallet name: {name}, length: {len(name)}")
        if not name or len(name) < 3 or len(name) > 50:
            logger.error(f"Invalid wallet name length: {name}")
            return False
        return True

    def run_server(self):
        """Run the Flask server using Werkzeug's production server"""
        try:
            self.server = make_server('0.0.0.0', 4999, self.app, threaded=True)
            self.server.serve_forever()
        except Exception as e:
            logger.error(f"Error starting server: {e}")
            raise

    def run(self):
        """Start the server in a separate thread and return the thread"""
        server_thread = threading.Thread(target=self.run_server)
        server_thread.daemon = True
        server_thread.start()
        return server_thread

    def shutdown_server(self):
        """Shutdown the Flask server"""
        if self.server:
            self.server.shutdown()

if __name__ == '__main__':
    print("Starting SterlingX Wallet in headless mode...")
    print("Access the wallet at https://wallet.sterlingx.io")
    
    # Initialize the web wallet
    web_wallet = LightWalletWeb()
    
    # Start Flask server in a separate thread
    server_thread = web_wallet.run()
    
    # Keep the process alive until interrupted
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down...")
        web_wallet.shutdown_server()
        sys.exit(0) 
