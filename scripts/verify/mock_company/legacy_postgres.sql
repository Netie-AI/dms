-- A second system nobody documented: 60 tables with old short names, three of them useful.
CREATE TABLE "T_MCHN"("MCH_NO" text PRIMARY KEY, "MCH_DESC" text, "LINE_CD" text, "INST_DT" text);
INSERT INTO "T_MCHN" SELECT 'M'||lpad(i::text,3,'0'),(ARRAY['Press','Lathe','Oven','Packer'])[1+i%4]||' '||i,'L'||(1+i%5),to_char(date '2012-01-01'+i*37,'YYYYMMDD') FROM generate_series(1,80) i;
CREATE TABLE "T_DWNTM"("REC_ID" int PRIMARY KEY,"MCH_NO" text,"STRT_DT" text,"MINS" int,"RSN_CD" text);
SELECT setseed(0.7);
INSERT INTO "T_DWNTM" SELECT i,'M'||lpad((1+(random()*79)::int)::text,3,'0'),to_char(date '2025-01-01'+(random()*720)::int,'YYYYMMDD'),(5+random()*300)::int,(ARRAY['EL','ME','NM','CL'])[1+(random()*3)::int] FROM generate_series(1,300000) i;
CREATE TABLE "T_RSN"("RSN_CD" text PRIMARY KEY,"RSN_DESC" text);
INSERT INTO "T_RSN" VALUES ('EL','Electrical fault'),('ME','Mechanical fault'),('NM','No material'),('CL','Cleaning');
DO $$ BEGIN FOR i IN 1..57 LOOP EXECUTE format('CREATE TABLE "T_X%s"("ID" int PRIMARY KEY,"C1" text,"C2" numeric,"UPD_DT" text)',lpad(i::text,3,'0'));
 EXECUTE format('INSERT INTO "T_X%s" SELECT g,md5(g::text),g*1.5,''20260101'' FROM generate_series(1,200) g',lpad(i::text,3,'0')); END LOOP; END $$;
ANALYZE;
