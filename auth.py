from functools import wraps
from flask import session, redirect, url_for, flash, request
from models import Session, User
import jwt
import os
import datetime

# Generate a random secret key if not exists
SECRET_KEY = os.environ.get('SECRET_KEY') or os.urandom(24).hex()

def create_token(user_id):
    """Create a JWT token for the user"""
    payload = {
        'user_id': user_id,
        'exp': datetime.datetime.utcnow() + datetime.timedelta(days=1)
    }
    return jwt.encode(payload, SECRET_KEY, algorithm='HS256')

def verify_token(token):
    """Verify a JWT token and return the user_id"""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=['HS256'])
        return payload.get('user_id')
    except:
        return None

def login_required(f):
    """Decorator to require login for routes"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def get_current_user():
    """Get the current logged-in user"""
    if 'user_id' not in session:
        return None
    db_session = Session()
    try:
        return db_session.query(User).filter_by(id=session['user_id']).first()
    finally:
        db_session.close()

def authenticate_user(username, password):
    """Authenticate a user and return user object if successful"""
    db_session = Session()
    try:
        user = db_session.query(User).filter_by(username=username).first()
        if user and user.verify_password(password):
            return user.id  # Return user ID instead of user object
        return None
    finally:
        db_session.close()

def register_user(username, email, password):
    """Register a new user and return the user ID"""
    db_session = Session()
    try:
        # Check if username or email already exists
        if db_session.query(User).filter_by(username=username).first():
            raise ValueError("Username already exists")
        if db_session.query(User).filter_by(email=email).first():
            raise ValueError("Email already exists")
            
        # Create new user
        user = User(
            username=username,
            email=email,
            password_hash=User.hash_password(password)
        )
        db_session.add(user)
        db_session.commit()
        return user.id  # Return user ID instead of user object
    except:
        db_session.rollback()
        raise
    finally:
        db_session.close() 