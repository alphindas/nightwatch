"""Made-up banking data. No real customers, accounts or merchants."""

TRANSACTIONS = {
    "cust-001": [
        {
            "id": "TXN-5001",
            "date": "2026-11-30",
            "type": "transfer",
            "amount": 2500.00,
            "currency": "INR",
            "status": "pending",
            "transfer_id": "TRF-1001",
        },
        {
            "id": "TXN-5002",
            "date": "2026-11-28",
            "type": "card",
            "amount": 320.00,
            "currency": "INR",
            "status": "completed",
            "merchant": "Demo Grocery",
        },
    ],
    "cust-002": [
        {
            "id": "TXN-6001",
            "date": "2026-11-29",
            "type": "card",
            "amount": 499.00,
            "currency": "INR",
            "status": "completed",
            "merchant": "Demo Stream",
        },
        {
            "id": "TXN-6002",
            "date": "2026-11-29",
            "type": "card",
            "amount": 499.00,
            "currency": "INR",
            "status": "pending hold",
            "merchant": "Demo Stream",
        },
    ],
    "cust-003": [
        {
            "id": "TXN-7001",
            "date": "2026-11-27",
            "type": "transfer",
            "amount": 12000.00,
            "currency": "INR",
            "status": "failed",
            "transfer_id": "TRF-1002",
        },
        {
            "id": "TXN-7002",
            "date": "2026-11-26",
            "type": "transfer",
            "amount": 800.00,
            "currency": "INR",
            "status": "completed",
            "transfer_id": "TRF-1003",
        },
    ],
}

TRANSFERS = {
    "TRF-1001": {
        "id": "TRF-1001",
        "amount": 2500.00,
        "currency": "INR",
        "status": "pending",
        "note": "Waiting for the receiving bank. Usually done within one working day.",
    },
    "TRF-1002": {
        "id": "TRF-1002",
        "amount": 12000.00,
        "currency": "INR",
        "status": "failed",
        "note": "The receiving account number was rejected. The money was returned.",
    },
    "TRF-1003": {
        "id": "TRF-1003",
        "amount": 800.00,
        "currency": "INR",
        "status": "completed",
        "note": "Received by the other bank.",
    },
}
