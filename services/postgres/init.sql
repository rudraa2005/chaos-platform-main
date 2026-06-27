-- Initialize the application database

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    item_name VARCHAR(100) NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS inventory (
    id SERIAL PRIMARY KEY,
    item_name VARCHAR(100) UNIQUE NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0,
    price NUMERIC(10, 2) NOT NULL DEFAULT 0.00
);

-- Seed inventory data
INSERT INTO inventory (item_name, stock, price) VALUES
    ('Widget A', 100, 9.99),
    ('Widget B', 50, 19.99),
    ('Widget C', 200, 4.99),
    ('Gadget X', 75, 29.99),
    ('Gadget Y', 30, 49.99)
ON CONFLICT (item_name) DO NOTHING;
