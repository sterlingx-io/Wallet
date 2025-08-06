from sqlalchemy import create_engine, Column, Integer, String, ForeignKey, DateTime, Boolean, Float
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship, sessionmaker
from datetime import datetime
import os
import bcrypt
from pathlib import Path

# Get the home directory and create .sterlingx directory if it doesn't exist
home_dir = os.path.expanduser("~")
db_dir = os.path.join(home_dir, ".sterlingx")
os.makedirs(db_dir, exist_ok=True)

# Create database engine
db_path = os.path.join(db_dir, "sterlingx.db")
engine = create_engine(f'sqlite:///{db_path}')
Session = sessionmaker(bind=engine)

Base = declarative_base()

class User(Base):
    __tablename__ = 'users'
    
    id = Column(Integer, primary_key=True)
    username = Column(String(50), unique=True, nullable=False)
    email = Column(String(120), unique=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    is_active = Column(Boolean, default=True)
    reset_token = Column(String(100), unique=True, nullable=True)
    reset_token_expiry = Column(DateTime, nullable=True)
    
    # Relationships
    wallets = relationship("UserWallet", back_populates="user", cascade="all, delete-orphan")
    staking_wallet = relationship("StakingWallet", back_populates="user", uselist=False, cascade="all, delete-orphan")
    
    @staticmethod
    def hash_password(password):
        return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
    
    def verify_password(self, password):
        return bcrypt.checkpw(password.encode('utf-8'), self.password_hash.encode('utf-8'))

class UserWallet(Base):
    __tablename__ = 'user_wallets'
    
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    wallet_data = Column(String, nullable=False)  # JSON string of wallet data
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship with user
    user = relationship("User", back_populates="wallets")

class StakingWallet(Base):
    __tablename__ = 'staking_wallets'
    
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    wallet_address = Column(String(255), unique=True, nullable=False)
    encrypted_private_key = Column(String(255), nullable=False)
    total_staked = Column(Float, default=0.0)
    last_withdrawal_date = Column(DateTime, nullable=True)
    withdrawal_amount = Column(Float, default=0.0)  # Amount withdrawn in last 30 days
    start_date = Column(DateTime, nullable=True)  # New field for tracking staking start date
    created_at = Column(DateTime, default=datetime.utcnow)
    user = relationship("User", back_populates="staking_wallet")

class GlobalSettings(Base):
    __tablename__ = 'global_settings'
    
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True, nullable=False)
    value = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    def __repr__(self):
        return f"<GlobalSettings(key='{self.key}', value='{self.value}')>"

# Create all tables
Base.metadata.create_all(engine)

# Add start_date column if it doesn't exist
with engine.connect() as conn:
    try:
        # Check if start_date column exists
        result = conn.execute("PRAGMA table_info(staking_wallets)")
        columns = [row[1] for row in result.fetchall()]
        
        if 'start_date' not in columns:
            # Create new table with start_date column
            conn.execute("""
                CREATE TABLE staking_wallets_new (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    wallet_address VARCHAR(255) NOT NULL UNIQUE,
                    encrypted_private_key VARCHAR(255) NOT NULL,
                    total_staked FLOAT DEFAULT 0.0,
                    last_withdrawal_date DATETIME,
                    withdrawal_amount FLOAT DEFAULT 0.0,
                    start_date DATETIME,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                )
            """)
            
            # Copy data from old table to new table
            conn.execute("""
                INSERT INTO staking_wallets_new 
                SELECT id, user_id, wallet_address, encrypted_private_key, 
                       total_staked, last_withdrawal_date, withdrawal_amount, 
                       NULL as start_date, created_at 
                FROM staking_wallets
            """)
            
            # Drop old table and rename new table
            conn.execute("DROP TABLE staking_wallets")
            conn.execute("ALTER TABLE staking_wallets_new RENAME TO staking_wallets")
            conn.commit()
    except Exception as e:
        print(f"Error adding start_date column: {str(e)}")
        conn.rollback()

# Add reset token columns if they don't exist
with engine.connect() as conn:
    try:
        # Check if reset_token columns exist
        result = conn.execute("PRAGMA table_info(users)")
        columns = [row[1] for row in result.fetchall()]
        
        if 'reset_token' not in columns or 'reset_token_expiry' not in columns:
            # Create new table with reset token columns
            conn.execute("""
                CREATE TABLE users_new (
                    id INTEGER PRIMARY KEY,
                    username VARCHAR(50) NOT NULL UNIQUE,
                    email VARCHAR(120) NOT NULL UNIQUE,
                    password_hash VARCHAR(128) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    is_active BOOLEAN DEFAULT 1,
                    reset_token VARCHAR(100) UNIQUE,
                    reset_token_expiry DATETIME
                )
            """)
            
            # Copy data from old table to new table
            conn.execute("""
                INSERT INTO users_new 
                SELECT id, username, email, password_hash, created_at, is_active,
                       NULL as reset_token, NULL as reset_token_expiry
                FROM users
            """)
            
            # Drop old table and rename new table
            conn.execute("DROP TABLE users")
            conn.execute("ALTER TABLE users_new RENAME TO users")
            conn.commit()
    except Exception as e:
        print(f"Error adding reset token columns: {str(e)}")
        conn.rollback() 