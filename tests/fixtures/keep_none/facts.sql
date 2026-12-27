-- Invented data.
CREATE SCHEMA bronze;
CREATE TABLE bronze.towns(town VARCHAR PRIMARY KEY, region VARCHAR);
INSERT INTO bronze.towns VALUES ('T1','North'),('T2','South');
CREATE TABLE bronze.suppliers(supplier_id VARCHAR PRIMARY KEY, supplier_name VARCHAR, late INTEGER, town VARCHAR REFERENCES bronze.towns(town), closed_on DATE);
INSERT INTO bronze.suppliers VALUES ('S1','Aldi',1,'T1',NULL),
  ('S2','Boron',1,'T1',NULL),
  ('S3','Cobalt',0,'T2',NULL),
  ('S4','Dyn',1,'T2',NULL),
  ('S5','Eon',1,'T2',DATE '2026-05-01');
CREATE TABLE bronze.products(sku VARCHAR PRIMARY KEY, grp VARCHAR);
INSERT INTO bronze.products VALUES ('P1','Bolts'),('P2','Bolts'),('P3','Nuts');
CREATE TABLE bronze.product_names(sku VARCHAR REFERENCES bronze.products(sku), lang VARCHAR, title VARCHAR);
INSERT INTO bronze.product_names VALUES ('P1','en','Hex bolt'),
  ('P1','de','Sechskant'),
  ('P2','en','Eye bolt'),
  ('P2','de','Auge'),
  ('P3','de','Mutter');
CREATE TABLE bronze.prices(sku VARCHAR REFERENCES bronze.products(sku), month DATE, price INTEGER);
INSERT INTO bronze.prices VALUES ('P1','2026-01-01',5),('P1','2026-03-01',6),('P2','2026-01-01',7);
CREATE TABLE bronze.months(month DATE PRIMARY KEY, label VARCHAR, first_day DATE, last_day DATE);
INSERT INTO bronze.months VALUES ('2026-01-01','Jan','2026-01-01','2026-01-31'),
  ('2026-02-01','Feb','2026-02-01','2026-02-28'),
  ('2026-03-01','Mar','2026-03-01','2026-03-31');
CREATE TABLE bronze.orders(order_id VARCHAR PRIMARY KEY, supplier_id VARCHAR REFERENCES bronze.suppliers(supplier_id), sku VARCHAR REFERENCES bronze.products(sku), status VARCHAR, amount INTEGER, day DATE, created_at TIMESTAMP, month DATE REFERENCES bronze.months(month), cancelled_on DATE);
INSERT INTO bronze.orders VALUES
('O1','S1','P1','Open',5,'2026-01-03','2026-01-03 08:00','2026-01-01',NULL),
('O2','S3','P1','Shipped',6,'2026-01-03','2026-01-03 09:00','2026-01-01',NULL),
('O3','S3','P2','Open',7,'2026-01-20','2026-01-20 10:00','2026-01-01',NULL),
('O4','S4','P3','Open',8,'2026-03-02','2026-03-02 11:00','2026-03-01',NULL),
('O5','S5','P2','Open',9,'2026-03-02','2026-03-02 12:00','2026-03-01','2026-03-05'),
('O6','S5','P1','Open',9,'2026-03-09','2026-03-09 13:00','2026-03-01',NULL),
('O7',NULL,'P3','Open',4,'2026-03-10','2026-03-10 13:00','2026-03-01',NULL);
CREATE TABLE bronze.order_states(order_id VARCHAR REFERENCES bronze.orders(order_id), state VARCHAR, valid_to DATE);
INSERT INTO bronze.order_states VALUES ('O1','new','2026-01-04'),
  ('O1','packed',NULL),
  ('O2','new','2026-01-04'),
  ('O2','sent',NULL),
  ('O3','new',NULL),
  ('O4','new','2026-03-03'),
  ('O4','packed',NULL),
  ('O5','new','2026-03-05'),
  ('O6','new',NULL);
CREATE TABLE bronze.targets(supplier_id VARCHAR REFERENCES bronze.suppliers(supplier_id), month DATE REFERENCES bronze.months(month), target INTEGER);
INSERT INTO bronze.targets VALUES ('S1','2026-01-01',3),
  ('S1','2026-03-01',3),
  ('S3','2026-01-01',3),
  ('S5','2026-03-01',2);
CREATE TABLE bronze.staff(staff_id VARCHAR PRIMARY KEY, staff_name VARCHAR, boss_id VARCHAR REFERENCES bronze.staff(staff_id));
INSERT INTO bronze.staff VALUES ('E1','Ada',NULL);
INSERT INTO bronze.staff VALUES ('E2','Ben','E1'),('E3','Cyd','E1');
INSERT INTO bronze.staff VALUES ('E4','Dov','E2');
CREATE TABLE bronze.tickets(ticket_id VARCHAR PRIMARY KEY, staff_id VARCHAR REFERENCES bronze.staff(staff_id), state VARCHAR);
INSERT INTO bronze.tickets VALUES ('K1','E2','open'),
  ('K2','E2','done'),
  ('K3',NULL,'open'),
  ('K4','E3','open');
