// Global variables
let selectedWallet = null;
let selectedWalletAddress = null;

// Add these at the top of the file, after any existing global variables
let walletCache = {
    lastUpdate: 0,
    data: null,
    isUpdating: false
};

let balanceCache = {
    lastUpdate: 0,
    data: {},
    isUpdating: false
};

// Add rate limiting configuration
const RATE_LIMIT = {
    delay: 1000, // 1 second between requests
    maxRetries: 3,
    timeout: 30000 // 30 seconds total timeout
};

// Add these constants at the top with other constants
const TRANSACTION_CONFIG = {
    initialDelay: 10000, // 10 seconds initial delay after sending transaction
    confirmationDelay: 10000, // 10 seconds between confirmation checks
    maxConfirmationAttempts: 12, // Try for 2 minutes total
    balanceUpdateDelay: 5000, // 5 seconds between balance updates
    maxBalanceRetries: 5
};

// Update these constants at the top
const CACHE_CONFIG = {
    loadTimeout: 2000, // 2 seconds
    maxAttempts: 3, // Maximum number of attempts for loading
    requestDelay: 2000, // 2 second delay between requests
    maxConcurrentRequests: 1, // Only allow one request at a time
    connectionTimeout: 5000 // 5 seconds for connection timeout
};

// Global variable to track active requests
let activeRequest = null;

// Request queue to prevent concurrent requests
let requestQueue = Promise.resolve();
let lastRequestTime = 0;
let isProcessing = false;

// Initialize the page
document.addEventListener('DOMContentLoaded', function() {
    loadWallets();
    
    // Initialize refresh balances button
    document.getElementById('refresh-balances').addEventListener('click', async function() {
        // Show loading state
        const button = this;
        const originalText = button.innerHTML;
        button.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Refreshing...';
        button.disabled = true;
        
        try {
            // Call the refresh balances endpoint
            const response = await fetch('/api/refresh-balances', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                }
            });
            
            const data = await response.json();
            
            if (data.status === 'success' && data.wallets) {
                // Filter out staking wallets before updating the display
                const regularWallets = data.wallets.filter(wallet => !wallet.is_staking);
                
                // Update the wallet list with filtered data
                displayWallets(regularWallets);
                
                // If a wallet is selected, update its balance
                if (selectedWallet && !selectedWallet.is_staking) {
                    const updatedWallet = regularWallets.find(w => w.address === selectedWallet.address);
                    if (updatedWallet) {
                        selectedWallet.balance = updatedWallet.balance;
                        document.getElementById('selected-wallet-balance').textContent = Math.floor(updatedWallet.balance).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
                    }
                }
                
                // Update staking wallet balance if it exists in the response
                const stakingWallet = data.wallets.find(w => w.is_staking);
                if (stakingWallet) {
                    document.getElementById('total-staked').textContent = Math.floor(stakingWallet.balance).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
                }
                
                showSuccess('Balances refreshed successfully');
            } else {
                throw new Error(data.message || 'Failed to refresh balances');
            }
        } catch (error) {
            console.error('Error refreshing balances:', error);
            showError('Failed to refresh balances: ' + error.message);
        } finally {
            // Re-enable button and restore original text
            button.innerHTML = originalText;
            button.disabled = false;
        }
    });

    // Initialize copy icon functionality
    document.addEventListener('click', function(e) {
        if (e.target.classList.contains('copy-icon')) {
            e.preventDefault();
            e.stopPropagation();
            const walletItem = e.target.closest('.list-group-item');
            const address = walletItem.getAttribute('data-address');
            copyWalletAddress(address);
        }
    });
});

// Helper function to cleanup request
function cleanupRequest() {
    if (activeRequest) {
        try {
            activeRequest.abort();
        } catch (e) {
            console.warn('Error aborting request:', e);
        }
        activeRequest = null;
    }
}

// Helper function to fetch with timeout, retries, and queue
async function fetchWithRetry(url, options = {}, timeout = CACHE_CONFIG.loadTimeout, maxAttempts = CACHE_CONFIG.maxAttempts) {
    // Add to request queue
    requestQueue = requestQueue.then(async () => {
        if (isProcessing) {
            throw new Error('Another request is in progress');
        }

        isProcessing = true;
        try {
            // Calculate delay needed
            const now = Date.now();
            const timeSinceLastRequest = now - lastRequestTime;
            const delayNeeded = Math.max(0, CACHE_CONFIG.requestDelay - timeSinceLastRequest);
            
            if (delayNeeded > 0) {
                await new Promise(resolve => setTimeout(resolve, delayNeeded));
            }
            
            let attempts = 0;
            let lastError = null;

            while (attempts < maxAttempts) {
                attempts++;
                const controller = new AbortController();
                const id = setTimeout(() => controller.abort(), timeout);
                
                try {
                    const response = await fetch(url, {
                        ...options,
                        signal: controller.signal,
                        keepalive: true
                    });
                    clearTimeout(id);
                    
                    if (!response.ok) {
                        throw new Error(`HTTP error! status: ${response.status}`);
                    }
                    
                    lastRequestTime = Date.now();
                    return response;
                } catch (error) {
                    clearTimeout(id);
                    lastError = error;
                    if (attempts < maxAttempts) {
                        // Exponential backoff for retries
                        const backoffDelay = Math.min(1000 * Math.pow(2, attempts), 8000);
                        await new Promise(resolve => setTimeout(resolve, backoffDelay));
                    }
                }
            }
            
            throw lastError;
        } finally {
            isProcessing = false;
        }
    });

    return requestQueue;
}

// Helper function to show error
function showLoadingError(message) {
    const walletDropdown = document.getElementById('wallet-dropdown');
    showError(message);
    walletDropdown.innerHTML = '<div class="text-center p-3">Failed to load wallets. <button class="btn btn-sm btn-primary mt-2" onclick="loadWallets()">Try Again</button></div>';
}

// Load wallets from the API
async function loadWallets() {
    // Show loading state
    const walletDropdown = document.getElementById('wallet-dropdown');
    walletDropdown.innerHTML = '<div class="text-center p-3"><i class="fas fa-spinner fa-spin"></i> Loading wallets...</div>';
    
    try {
        const response = await fetchWithRetry('/api/wallets');
        const data = await response.json();
        
        if (data.status === 'success' && data.wallets) {
            // Initialize wallet balances
            const wallets = data.wallets.map(wallet => {
                wallet.balance = parseFloat(wallet.balance) || 0;
                return wallet;
            });
            
            // Update wallet cache
            walletCache.data = wallets;
            walletCache.lastUpdate = Date.now();
            
            // Display wallets
            displayWallets(wallets);
            
            // Update selected wallet's balance if it exists
            if (selectedWallet) {
                const updatedWallet = wallets.find(w => w.address === selectedWallet.address);
                if (updatedWallet) {
                    selectedWallet.balance = updatedWallet.balance;
                    document.getElementById('selected-wallet-balance').textContent = Math.floor(updatedWallet.balance).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
                }
            }
            
            // Select first wallet if none is selected
            if (!selectedWallet && wallets.length > 0) {
                selectWallet(wallets[0]);
            }
        } else {
            throw new Error(data.message || 'Invalid response format');
        }
    } catch (error) {
        console.error('Error loading wallets:', error);
        showLoadingError(error.message);
    }
}

// New function to update a single wallet's balance
async function updateSingleBalance(wallet) {
    try {
        const response = await fetch(`/api/wallets/${wallet.address}/balance`);
        if (!response.ok) {
            throw new Error(`HTTP error! status: ${response.status}`);
        }
        
        const data = await response.json();
        if (data.status === 'success') {
            const balance = parseFloat(data.balance);
            if (!isNaN(balance)) {
                wallet.balance = balance;
                balanceCache.data[wallet.address] = {
                    balance: balance,
                    lastUpdate: Date.now()
                };
                displayWallets(walletCache.data);
            }
        }
    } catch (error) {
        console.warn(`Failed to get balance for ${wallet.address}:`, error);
        // Don't show error to user, just keep existing balance
    }
}

// Format large numbers with abbreviations
function formatNumber(num) {
    if (num >= 1000000000) {
        return (num / 1000000000).toFixed(1) + 'B';
    } else if (num >= 1000000) {
        return (num / 1000000).toFixed(1) + 'M';
    } else if (num >= 1000) {
        return (num / 1000).toFixed(1) + 'K';
    } else {
        return num.toFixed(0);
    }
}

// Copy wallet address to clipboard
function copyWalletAddress(address) {
    // Create a temporary input element
    const tempInput = document.createElement('input');
    tempInput.value = address;
    document.body.appendChild(tempInput);
    
    // Select and copy the text
    tempInput.select();
    document.execCommand('copy');
    
    // Remove the temporary element
    document.body.removeChild(tempInput);
    
    // Show success message
    showSuccess('Address copied to clipboard!');
}

// Copy text to clipboard
function copyToClipboard(text) {
    // Create a temporary input element
    const tempInput = document.createElement('input');
    tempInput.style.position = 'absolute';
    tempInput.style.left = '-9999px';
    tempInput.value = text;
    document.body.appendChild(tempInput);
    
    // Select and copy the text
    tempInput.select();
    document.execCommand('copy');
    
    // Remove the temporary element
    document.body.removeChild(tempInput);
    
    // Show success message
    showSuccess('Copied to clipboard!');
}

// Display wallets in the dropdown
function displayWallets(wallets) {
    const walletDropdown = document.getElementById('wallet-dropdown');
    
    if (!wallets || wallets.length === 0) {
        walletDropdown.innerHTML = '<div class="text-center p-3">No wallets found</div>';
        return;
    }

    // Filter out the staking wallet using only the is_staking flag
    const regularWallets = wallets.filter(wallet => !wallet.is_staking);

    walletDropdown.innerHTML = regularWallets.map(wallet => {
        let balanceDisplay = '0';
        
        if (typeof wallet.balance === 'number' && !isNaN(wallet.balance)) {
            balanceDisplay = Math.floor(wallet.balance).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
        }
        
        return `
            <div class="wallet-option" data-address="${wallet.address}">
                <div class="wallet-info">
                    <div class="wallet-name">${wallet.name}</div>
                    <div class="wallet-address">
                        ${wallet.address}
                        <i class="fas fa-copy copy-icon" onclick="event.stopPropagation(); copyToClipboard('${wallet.address}')"></i>
                    </div>
                </div>
                <div class="wallet-balance">
                    ${balanceDisplay}
                </div>
            </div>
        `;
    }).join('');

    // Add click handlers to wallet options
    document.querySelectorAll('.wallet-option').forEach(option => {
        option.addEventListener('click', () => {
            const address = option.getAttribute('data-address');
            const wallet = regularWallets.find(w => w.address === address);
            if (wallet) {
                selectWallet(wallet);
            }
        });
    });

    // Select the first wallet by default if no wallet is selected
    if (!selectedWallet && regularWallets.length > 0) {
        selectWallet(regularWallets[0]);
    } else if (selectedWallet) {
        // Only update display if the selected wallet is not a staking wallet
        if (!selectedWallet.is_staking) {
            updateSelectedWalletDisplay(selectedWallet);
        } else {
            // If the selected wallet is a staking wallet, select the first regular wallet instead
            if (regularWallets.length > 0) {
                selectWallet(regularWallets[0]);
            }
        }
    }
}

// Select a wallet
function selectWallet(wallet) {
    selectedWallet = wallet;
    selectedWalletAddress = wallet.address;
    
    // Update the selector display
    updateSelectedWalletDisplay(wallet);
    
    // Close the dropdown
    const dropdown = document.getElementById('wallet-dropdown');
    const selector = document.querySelector('.wallet-selector');
    dropdown.classList.remove('show');
    selector.classList.remove('active');
    
    // Update wallet details
    document.getElementById('selected-wallet-name').textContent = wallet.name;
    document.getElementById('selected-wallet-address').textContent = wallet.address;
    document.getElementById('selected-wallet-balance').textContent = Math.floor(wallet.balance).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    
    // Show wallet details and hide "no wallet selected" message
    document.getElementById('wallet-details').style.display = 'block';
    document.getElementById('no-wallet-selected').style.display = 'none';
    
    // Load transaction history
    loadTransactionHistory(wallet.address);

    // Focus amount field after a short delay to ensure the container is visible
    setTimeout(() => document.getElementById('amount').focus(), 100);
}

// Load transaction history for a wallet
function loadTransactionHistory(address) {
    const historyContainer = document.getElementById('transaction-history');
    
    // Clear the history container immediately when switching wallets
    historyContainer.innerHTML = '<div class="text-muted text-center">Loading transactions...</div>';
    
    fetch(`/api/transactions/${address}`)
        .then(response => response.json())
        .then(data => {
            if (data.status === 'success') {
                // Only update if we're still on the same wallet
                if (selectedWalletAddress === address) {
                    displayTransactionHistory(data.transactions);
                }
            } else {
                if (selectedWalletAddress === address) {
                    historyContainer.innerHTML = '<div class="text-muted text-center">No transactions found</div>';
                }
            }
        })
        .catch(error => {
            console.error('Error loading transaction history:', error);
            if (selectedWalletAddress === address) {
                historyContainer.innerHTML = '<div class="text-muted text-center">No transactions found</div>';
            }
        });
}

// Display transaction history
function displayTransactionHistory(transactions) {
    const historyContainer = document.getElementById('transaction-history');
    
    // Only proceed if we have valid transaction data
    if (!Array.isArray(transactions) || transactions.length === 0) {
        historyContainer.innerHTML = '<div class="text-muted text-center">No transactions found</div>';
        return;
    }

    // Clear and update history only when we have new data
    historyContainer.innerHTML = '';

    transactions.forEach(tx => {
        const txItem = document.createElement('div');
        txItem.className = `transaction-item ${tx.type === 'sent' ? 'sent' : 'received'}`;
        
        const amount = parseFloat(tx.amount);
        const formattedAmount = formatNumber(amount);
        const timestamp = new Date(tx.timestamp * 1000).toLocaleString();
        
        txItem.innerHTML = `
            <div class="d-flex justify-content-between align-items-center">
                <div>
                    <strong>${tx.type === 'sent' ? 'Sent to' : 'Received from'}</strong>
                    <div class="text-muted small">${tx.counterparty}</div>
                </div>
                <div class="text-end">
                    <div class="${tx.type === 'sent' ? 'text-danger' : 'text-success'}">${tx.type === 'sent' ? '-' : '+'}${formattedAmount}</div>
                    <div class="text-muted small">${timestamp}</div>
                </div>
            </div>
        `;
        
        historyContainer.appendChild(txItem);
    });
}

// Show error message
function showError(message) {
    const alertDiv = document.createElement('div');
    alertDiv.className = 'alert alert-danger alert-dismissible fade show';
    alertDiv.innerHTML = `
        <strong>Error!</strong> ${message}
        <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
    `;
    document.querySelector('.container').insertBefore(alertDiv, document.querySelector('.row'));
    
    // Auto-dismiss after 5 seconds
    setTimeout(() => {
        alertDiv.remove();
    }, 5000);
}

// Show success message
function showSuccess(message) {
    const alertDiv = document.createElement('div');
    alertDiv.className = 'alert alert-success alert-dismissible fade show';
    alertDiv.innerHTML = `
        <strong>Success!</strong> ${message}
        <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
    `;
    document.querySelector('.container').insertBefore(alertDiv, document.querySelector('.row'));
    
    // Auto-dismiss after 5 seconds
    setTimeout(() => {
        alertDiv.remove();
    }, 5000);
}

// Update the send transaction form submission handler
document.getElementById('send-transaction-form').addEventListener('submit', async function(e) {
    e.preventDefault();
    
    if (!selectedWallet) {
        showError('Please select a wallet first');
        return;
    }

    const receiverAddress = document.getElementById('receiver-address').value;
    const amount = parseFloat(document.getElementById('amount').value);
    const fee = parseFloat(document.getElementById('fee').value);

    if (!receiverAddress || !amount || !fee) {
        showError('Please fill in all fields');
        return;
    }

    // Validate that receiver address is not the same as sender address
    if (receiverAddress === selectedWallet.address) {
        showError('Cannot send transaction to the same wallet address');
        return;
    }

    // Disable the form and show loading state
    const submitButton = this.querySelector('button[type="submit"]');
    const spinner = submitButton.querySelector('.loading-spinner');
    submitButton.disabled = true;
    spinner.style.display = 'inline-block';

    // Show success message immediately
    showSuccess('Transaction sent successfully!');

    // Reset form after validation
    this.reset();
    document.getElementById('fee').value = '1.0';  // Reset fee to default

    // Fire and forget the API call
    fetch('/api/transactions', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({
            sender_address: selectedWallet.address,
            receiver_address: receiverAddress,
            amount: amount,
            fee: fee
        })
    }).then(() => {
        // Refresh wallet list to update balances
        loadWallets();
        // Also refresh transaction history
        loadTransactionHistory(selectedWallet.address);
    }).catch(error => {
        console.error('Error sending transaction:', error);
    }).finally(() => {
        // Re-enable form and hide spinner
        submitButton.disabled = false;
        spinner.style.display = 'none';
    });
});

// Show create wallet modal
function showCreateWalletModal() {
    const modal = new bootstrap.Modal(document.getElementById('createWalletModal'));
    modal.show();
}

// Function to properly close the modal
function closeWalletModal() {
    const modalElement = document.getElementById('createWalletModal');
    const modal = bootstrap.Modal.getInstance(modalElement);
    if (modal) {
        modal.hide();
    } else {
        const newModal = new bootstrap.Modal(modalElement);
        newModal.hide();
    }
    
    // Remove backdrop and reset body state
    const backdrop = document.querySelector('.modal-backdrop');
    if (backdrop) {
        backdrop.remove();
    }
    document.body.classList.remove('modal-open');
    document.body.style.overflow = '';
    document.body.style.paddingRight = '';
    
    // Reset forms
    document.getElementById('createWalletForm').reset();
    document.getElementById('importWalletForm').reset();
    document.getElementById('createWalletForm').classList.remove('was-validated');
    document.getElementById('importWalletForm').classList.remove('was-validated');
}

// Add event listener for cancel button
document.getElementById('cancelWalletBtn').addEventListener('click', function() {
    closeWalletModal();
});

// Add event listener for modal close button
document.querySelector('#createWalletModal .btn-close').addEventListener('click', function() {
    closeWalletModal();
});

// Add event listener for modal hidden event
document.getElementById('createWalletModal').addEventListener('hidden.bs.modal', function () {
    closeWalletModal();
});

// Handle create wallet form submission
document.getElementById('createWalletBtn').addEventListener('click', function() {
    const walletName = document.getElementById('walletName').value.trim();
    const form = document.getElementById('createWalletForm');
    
    if (!walletName) {
        form.classList.add('was-validated');
        return;
    }

    fetch('/api/wallets', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({
            name: walletName
        })
    })
    .then(response => response.json())
    .then(data => {
        if (data.status === 'success') {
            closeWalletModal();
            showSuccess('Wallet created successfully!');
            loadWallets();
        } else {
            showError(data.message || 'Failed to create wallet');
        }
    })
    .catch(error => {
        console.error('Error creating wallet:', error);
        showError('Failed to create wallet: ' + error.message);
    });
});

// Add event listener for import wallet button
document.getElementById('importWalletBtn').addEventListener('click', async function() {
    const name = document.getElementById('importWalletName').value.trim();
    const privateKey = document.getElementById('privateKey').value.trim();
    const form = document.getElementById('importWalletForm');
    
    if (!name || !privateKey) {
        form.classList.add('was-validated');
        return;
    }

    try {
        const response = await fetch('/api/wallets/import', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({ 
                name: name,
                private_key: privateKey
            })
        });

        const data = await response.json();

        if (data.status === 'success') {
            closeWalletModal();
            showSuccess('Wallet imported successfully!');
            await loadWallets();
        } else {
            throw new Error(data.message || 'Failed to import wallet');
        }
    } catch (error) {
        console.error('Error:', error);
        showError(error.message || 'Failed to import wallet');
    }
});

// Delete wallet functionality
function deleteSelectedWallet() {
    if (!selectedWalletAddress) {
        showError('No wallet selected');
        return;
    }
    
    // Show confirmation modal
    const deleteWalletModal = new bootstrap.Modal(document.getElementById('deleteWalletModal'));
    deleteWalletModal.show();
    
    // Set up confirm button handler
    document.getElementById('confirm-delete').onclick = async function() {
        try {
            const response = await fetch(`/api/wallets/${selectedWalletAddress}`, {
                method: 'DELETE'
            });
            
            const data = await response.json();
            
            if (response.ok) {
                // Show success message
                showSuccess('Wallet deleted successfully');
                
                // Hide wallet details
                document.getElementById('wallet-details').style.display = 'none';
                document.getElementById('no-wallet-selected').style.display = 'block';
                
                // Clear selected wallet
                selectedWalletAddress = null;
                
                // Refresh wallet list
                loadWallets();
                
                // Hide modal
                deleteWalletModal.hide();
            } else {
                showError(data.error || 'Failed to delete wallet');
                deleteWalletModal.hide();
            }
        } catch (error) {
            showError('Error deleting wallet: ' + error.message);
            deleteWalletModal.hide();
        }
    };
}

// Copy selected wallet address to clipboard
function copyAddress() {
    if (selectedWallet) {
        copyToClipboard(selectedWallet.address);
    }
}

// Show private key
function showPrivateKey() {
    if (!selectedWalletAddress) {
        showError('No wallet selected');
        return;
    }
    
    // Show the private key modal
    const modal = new bootstrap.Modal(document.getElementById('showPrivateKeyModal'));
    modal.show();
    
    // Set up the copy button
    document.getElementById('copy-private-key').onclick = function() {
        const privateKeyInput = document.getElementById('private-key-display');
        privateKeyInput.select();
        document.execCommand('copy');
        showSuccess('Private key copied to clipboard!');
    };
    
    // Set up the toggle visibility button
    document.getElementById('toggle-private-key').onclick = function() {
        const privateKeyInput = document.getElementById('private-key-display');
        const icon = this.querySelector('i');
        if (privateKeyInput.type === 'password') {
            privateKeyInput.type = 'text';
            icon.classList.remove('fa-eye-slash');
            icon.classList.add('fa-eye');
        } else {
            privateKeyInput.type = 'password';
            icon.classList.remove('fa-eye');
            icon.classList.add('fa-eye-slash');
        }
    };
    
    // Get the private key immediately
    const privateKeyInput = document.getElementById('private-key-display');
    privateKeyInput.value = 'Loading...';
    
    fetch(`/api/wallets/${selectedWalletAddress}/private-key`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({})
    })
    .then(response => {
        if (!response.ok) {
            throw new Error('Failed to get private key');
        }
        return response.json();
    })
    .then(data => {
        if (data.status === 'success' && data.data && data.data.private_key) {
            privateKeyInput.value = data.data.private_key;
            showSuccess('Private key retrieved successfully');
        } else {
            privateKeyInput.value = '';
            showError(data.message || 'Failed to get private key');
        }
    })
    .catch(error => {
        console.error('Error getting private key:', error);
        privateKeyInput.value = '';
        showError('Failed to get private key');
    });
}

// Add staking-related functions
async function loadStakingWallet() {
    try {
        // Set loading state
        document.getElementById('total-staked').textContent = '--';
        document.getElementById('staking-balance').textContent = '--';
        document.getElementById('last-withdrawal').textContent = '--';
        document.getElementById('next-withdrawal').textContent = '--';
        document.getElementById('max-withdrawal').textContent = '--';

        const response = await fetch('/api/staking/wallet');
        const data = await response.json();
        
        if (data.status === 'success') {
            // Update staking information in the UI
            document.getElementById('total-staked').textContent = formatNumber(data.total_staked);
            document.getElementById('staking-balance').textContent = formatNumber(data.current_balance);
            
            // Update withdrawal information
            const lastWithdrawal = data.last_withdrawal_date ? new Date(data.last_withdrawal_date).toLocaleDateString() : 'Never';
            document.getElementById('last-withdrawal').textContent = lastWithdrawal;
            
            // Calculate and display next available withdrawal
            const nextWithdrawal = calculateNextWithdrawal(data.last_withdrawal_date);
            document.getElementById('next-withdrawal').textContent = nextWithdrawal;
            
            // Update maximum withdrawal amount
            const maxWithdrawal = data.total_staked / 60;
            document.getElementById('max-withdrawal').textContent = formatNumber(maxWithdrawal);
            
            // Store staking wallet data for later use
            window.stakingWallet = data;
        } else {
            throw new Error(data.message || 'Failed to load staking wallet');
        }
    } catch (error) {
        console.error('Error loading staking wallet:', error);
        showError('Failed to load staking wallet: ' + error.message);
    }
}

function calculateNextWithdrawal(lastWithdrawalDate) {
    if (!lastWithdrawalDate) {
        return 'Available now';
    }
    
    const lastWithdrawal = new Date(lastWithdrawalDate);
    const nextAvailable = new Date(lastWithdrawal.getTime() + (30 * 24 * 60 * 60 * 1000)); // 30 days
    const now = new Date();
    
    if (now >= nextAvailable) {
        return 'Available now';
    }
    
    const daysLeft = Math.ceil((nextAvailable - now) / (24 * 60 * 60 * 1000));
    return `In ${daysLeft} days`;
}

async function withdrawFromStaking(amount, destinationAddress) {
    // Get the submit button and store its original text
    const submitButton = document.querySelector('#staking-withdraw-form button[type="submit"]');
    const originalButtonText = submitButton.innerHTML;
    
    // Show loading spinner
    submitButton.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Processing...';
    submitButton.disabled = true;
    
    try {
        const response = await fetch('/api/staking/withdraw', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                amount: amount,
                destination_address: destinationAddress
            })
        });
        
        const data = await response.json();
        
        if (data.status === 'success') {
            showAlert('Withdrawal successful', 'success');
            loadStakingAndRewards(); // Refresh staking data
            // Close the modal
            const modal = bootstrap.Modal.getInstance(document.getElementById('stakingModal'));
            modal.hide();
        } else {
            showAlert(data.message || 'Withdrawal failed', 'danger');
        }
    } catch (error) {
        console.error('Error withdrawing from staking:', error);
        showAlert('Failed to withdraw from staking', 'danger');
    } finally {
        // Restore button state
        submitButton.innerHTML = originalButtonText;
        submitButton.disabled = false;
    }
}

// Add event listener for staking deposit form
document.getElementById('staking-deposit-form').addEventListener('submit', async function(e) {
    e.preventDefault();
    
    const amount = parseFloat(document.getElementById('deposit-amount').value);
    const senderAddress = selectedWalletAddress; // Use the currently selected wallet
    
    if (!amount || !senderAddress) {
        showError('Please enter an amount and select a wallet');
        return;
    }
    
    // Disable form and show loading state
    const submitButton = this.querySelector('button[type="submit"]');
    const originalButtonText = submitButton.innerHTML;
    submitButton.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Processing...';
    submitButton.disabled = true;
    
    try {
        const response = await fetch('/api/staking/deposit', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                amount: amount,
                sender_address: senderAddress
            })
        });
        
        const data = await response.json();
        
        if (data.status === 'success') {
            showSuccess('Deposit successful!');
            this.reset();
        } else {
            throw new Error(data.message || 'Failed to deposit');
        }
    } catch (error) {
        console.error('Error depositing to staking:', error);
        showError('Failed to deposit: ' + error.message);
    } finally {
        // Re-enable form
        submitButton.innerHTML = originalButtonText;
        submitButton.disabled = false;
    }
});

// Add event listener for staking tab
document.querySelector('a[href="#staking"]').addEventListener('click', function() {
    loadStakingWallet();
});

function updateStakingInfo() {
    fetch('/api/staking/wallet')
        .then(response => response.json())
        .then(data => {
            if (data.status === 'success') {
                const stakingInfo = data.data;
                document.getElementById('staking-address').textContent = stakingInfo.address;
                document.getElementById('staking-balance').textContent = formatNumber(stakingInfo.current_balance);
                document.getElementById('total-staked').textContent = formatNumber(stakingInfo.total_staked);
                
                // Update maximum withdrawal amount
                const maxWithdrawal = stakingInfo.max_withdrawal || 0;
                document.getElementById('max-withdrawal').textContent = formatNumber(maxWithdrawal);
                
                // Update days remaining if available
                if (stakingInfo.days_remaining !== null) {
                    const daysRemaining = stakingInfo.days_remaining;
                    if (daysRemaining > 0) {
                        document.getElementById('days-remaining').textContent = 
                            `${daysRemaining} days remaining until full withdrawal`;
                    } else {
                        document.getElementById('days-remaining').textContent = 
                            'Full withdrawal available';
                    }
                } else {
                    document.getElementById('days-remaining').textContent = '';
                }
            }
        })
        .catch(error => {
            console.error('Error updating staking info:', error);
            showError('Failed to update staking info');
        });
} 