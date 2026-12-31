-- The same company's CRM and HR, in MariaDB, keyed by the ERP's customer code.
CREATE DATABASE crm; USE crm;
CREATE TABLE accounts(acct_id INT PRIMARY KEY, erp_cust_code VARCHAR(10), industry VARCHAR(40), csat TINYINT, account_owner VARCHAR(10), KEY(erp_cust_code));
INSERT INTO accounts SELECT seq, CONCAT('C',LPAD(seq,6,'0')), ELT(1+FLOOR(RAND(1)*5),'Construction','Food','Oil and gas','Education','Retail'), IF(RAND(2)<0.2,NULL,1+FLOOR(RAND(3)*5)), CONCAT('SP',LPAD(1+FLOOR(RAND(4)*60),3,'0')) FROM seq_1_to_38000;
CREATE TABLE tickets(ticket_id INT PRIMARY KEY, acct_id INT, opened_at DATETIME, closed_at DATETIME, priority VARCHAR(10), category VARCHAR(30), state VARCHAR(12), KEY(acct_id), KEY(opened_at));
INSERT INTO tickets SELECT i, a, o, IF(r<0.9, o + INTERVAL FLOOR(1+r2*200) HOUR, NULL), ELT(1+FLOOR(r3*4),'low','normal','normal','high'), ELT(1+FLOOR(r4*5),'Late delivery','Wrong item','Damaged','Billing','Warranty'), IF(r<0.9,'closed','open')
 FROM (SELECT seq i, 1+FLOOR(RAND(5)*38000) a, '2024-01-01' + INTERVAL FLOOR(RAND(6)*1562400) MINUTE o, RAND(7) r, RAND(8) r2, RAND(9) r3, RAND(10) r4 FROM seq_1_to_400000) s;
CREATE TABLE staff(emp_no VARCHAR(8) PRIMARY KEY, full_name VARCHAR(60), department VARCHAR(30), branch_code VARCHAR(5), joined_on DATE, left_on DATE, monthly_salary DECIMAL(10,2));
INSERT INTO staff SELECT CONCAT('E',LPAD(seq,4,'0')), CONCAT(ELT(1+seq%8,'Azlan','Chong','Devi','Lina','Omar','Priya','Wei','Zul'),' ',ELT(1+seq%5,'Hashim','Lee','Nair','Ong','Yusof')), ELT(1+FLOOR(RAND(11)*5),'Sales','Warehouse','Finance','Service','IT'), ELT(1+seq%6,'KUL','PEN','JHB','IPH','KCH','BKI'), '2015-01-01' + INTERVAL FLOOR(RAND(12)*4200) DAY, IF(RAND(13)<0.12,'2026-01-05' + INTERVAL FLOOR(RAND(14)*340) DAY,NULL), 2200+FLOOR(RAND(15)*9000) FROM seq_1_to_620;
ANALYZE TABLE accounts, tickets, staff;
