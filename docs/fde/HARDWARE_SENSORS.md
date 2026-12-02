# Hardware and sensor installation guide (factory and warehouse sites)

Audience: the FDE and the customer's maintenance or OT lead. Goal: get machine and sensor data into a SQL database that DMS can connect to read-only, safely, in the first week of a deployment.

**What DMS does and does not do here.** DMS has no MQTT, OPC UA or Modbus connector, and it never talks to a PLC, a drive or a sensor. It connects read-only to a SQL database (PostgreSQL, MySQL/MariaDB, SQL Server, SQLite; see the engine matrix in [RUNBOOK.md](RUNBOOK.md)). So the plant-floor job is: sensors and PLCs, then a gateway, then a broker or collector, then a database. DMS starts at the database. TimescaleDB is a PostgreSQL extension, so DMS connects to it as `postgresql` [11].

Numbers in brackets are sources, listed at the end. Read the vendor manual for every device; this page is orientation, not a substitute for it.

## 1. The reference path

```
 Sensors / meters / PLCs           Level 0-1: field and control
        |  4-20 mA, 0-10 V, dry contact, RS-485 (Modbus RTU)
        v
 PLC or IoT gateway                Level 1-2: reads registers or tags
        |  Modbus TCP (502), OPC UA (4840), EtherNet/IP, vendor protocol
        v
 Collector + MQTT broker           Level 3: site operations, on an OT/IT boundary host
        |  MQTT (1883 inside the site only, 8883 with TLS) [3][4]
        v
 Landing database                  PostgreSQL or TimescaleDB, in a DMZ
        |  read-only SQL login, one port, outbound or VPN
        v
 DMS (Netie hosted VM)             copies granted tables to DuckDB, answers there
```

Levels follow the zone model in NIST SP 800-82r3 and ISA/IEC 62443 (zones and conduits) [7][8]. The rule that matters: data flows up and out. Nothing from the DMS side reaches down into Level 0-2.

## 2. Common sensors and what they are for

| Need | Typical sensor | Signal | Notes |
|---|---|---|---|
| Machine on/off, cycle counts | proximity or photoelectric sensor, PLC counter | digital input | count in the PLC, not in the database |
| Energy per machine or line | 3-phase power meter with current transformers (CT) | Modbus RTU or TCP | clamp-on CTs avoid cutting cables; a licensed electrician installs |
| Motor health | vibration (accelerometer) and temperature on the bearing housing | 4-20 mA or a smart sensor with Modbus/IO-Link | sample fast at the edge, store summaries (RMS per minute) |
| Compressed air, water, steam | flow meter, pressure transmitter | 4-20 mA or Modbus | air leaks are a common first insight |
| Cold room, warehouse climate | temperature and humidity probe or logger | Modbus, MQTT (wireless) | place away from doors and lights |
| Tank or silo level | ultrasonic or radar level transmitter | 4-20 mA | |
| Weighing, packing | load cell and indicator | RS-485 or Ethernet | calibrate with the customer's QA |
| Goods movement | barcode or RFID reader, WMS scans | already in the WMS database | often no new hardware is needed |

Analogue signals (4-20 mA, 0-10 V) go into a PLC or gateway input card that scales them to engineering units. Write the scaling (for example 4 mA = 0 bar, 20 mA = 10 bar) into the device sheet, because DMS will only ever see the scaled value.

## 3. Protocols, in one paragraph each

- **Modbus RTU and Modbus TCP.** A request and reply protocol from 1979; the master reads numbered registers from each device. RTU runs on RS-485 serial; TCP uses port 502 [1][2]. There is no built-in security in classic Modbus, so keep it inside the OT network. Get the register map from the device manual: address, data type (16-bit, 32-bit float, word order), scaling and unit. Most first-week bugs are word order and off-by-one addressing.
- **OPC UA.** The vendor-neutral way modern PLCs and SCADA systems publish named tags, with types, and with built-in authentication and encryption. Port 4840 by default [5][6]. If the PLC or SCADA already has an OPC UA server, read from it rather than wiring new Modbus.
- **MQTT.** A light publish and subscribe protocol: devices or gateways publish readings to topics on a broker, and collectors subscribe. Port 1883 plain, 8883 with TLS [3][4]. Use TLS and a username per gateway; never expose a broker to the internet. **Sparkplug B** adds a standard topic layout and payload for industrial MQTT, so tags and device state arrive with names and types [9].
- **EtherNet/IP and vendor protocols** (Rockwell, Siemens S7 and others). Read them through the PLC's OPC UA server or a gateway that supports the protocol, rather than with custom code [10].

## 4. Gateways and collectors

Pick the simplest thing the site's OT lead will support after we leave.

| Option | When | Notes |
|---|---|---|
| The PLC or SCADA's own OPC UA server, plus a collector | the site already has SCADA | no new field wiring |
| Industrial IoT gateway (DIN-rail, RS-485 plus Ethernet) | standalone meters and sensors on Modbus | many run Node-RED or ship an MQTT client |
| Node-RED on the gateway | small sites, mixed protocols | Modbus and OPC UA nodes exist; flows are visual and easy to hand over [12][13] |
| Telegraf on a Level 3 host | many devices, steady sampling | input plugins for Modbus, OPC UA and MQTT, and an output plugin that writes to PostgreSQL [14][15][16][17] |
| Eclipse Mosquitto broker | any MQTT design | small, standard, supports TLS and per-client auth [18] |
| SCADA SQL logging (for example Ignition SQL Bridge) | the site already licenses it | logs tags straight to a SQL table [19] |

Python libraries for a one-off check from a laptop on the OT network: pymodbus, opcua-asyncio and paho-mqtt [20][21][22]. Use them read-only.

## 5. How the data lands so DMS can use it

DMS answers from tables. Design them for questions, not for the device.

1. **Readings table (long format).** One row per reading:
   `ts timestamptz, site_id, device_id, metric, value double precision, unit, quality`.
   Store `ts` in UTC and say so in the column description. In TimescaleDB make it a hypertable on `ts` [11].
2. **Device table.** `device_id, device_name, line, area, machine, metric, unit, scaling, installed_at`. This is what lets an answer say "Line 2 compressor" instead of a device id (the same lesson as dms#638 rt08: label by name).
3. **Summary tables for DMS.** DMS copies each granted table in full, with a default cap of 500,000 rows per table (RUNBOOK section 1). Raw second-level readings will be truncated, and a truncated table is not the source. So grant DMS hourly or per-shift summaries, for example a TimescaleDB continuous aggregate or a scheduled `INSERT ... SELECT` into `readings_hourly(ts_hour, device_id, metric, avg, min, max, n)` [23]. Keep raw data at the site for engineers.
4. **Business tables beside them.** Shifts, production orders, downtime reasons, maintenance work orders, and the WMS or ERP tables. Insights come from joining machine data to these (energy per good unit, downtime by reason, cold-room excursions per delivery).
5. **Declare keys.** Primary keys on the device and business tables, and foreign keys from readings to devices. DMS derives its ontology links from declared keys and checks them against the rows; undeclared links become ask-backs.
6. **Read-only login.** Create the DMS login with SELECT on the summary, device and business tables only, as in [DATA_ACCESS_REQUEST.md](DATA_ACCESS_REQUEST.md).
7. **Refresh.** DMS re-pulls in full today (no incremental SQL refresh). Agree a weekly re-pull window and keep summary tables small enough to pull in minutes.

## 6. Network and cyber safety

- Keep Modbus and plain OPC UA inside the OT network. Put the collector, broker and landing database in a DMZ between OT and IT, with one conduit each way [7][8].
- The DMS side never opens a connection into OT. The landing database is reached over a VPN or an allow-listed address, on the database port only.
- Remove any direct internet exposure of OT devices; change default passwords; segment OT from IT; keep a manual fallback. These are CISA's primary mitigations for OT [24][25].
- Use TLS on MQTT (8883) and on the database connection. Until dms#772 merges, write the TLS mode in the tenant sheet.
- No remote write path exists, and none is to be built for this deployment: DMS is extract-only and never sends a command to a machine.

## 7. Electrical and site safety (Malaysia)

- Only a competent, licensed person does electrical work: wiring CTs, meters, power supplies and panel changes. In Malaysia electrical installation work and competency are regulated by the Energy Commission (Suruhanjaya Tenaga) under the Electricity Supply Act 1990 and its regulations [26]. Ask the customer for their registered electrical contractor.
- Follow the site's safety rules under the Occupational Safety and Health Act 1994, administered by DOSH [27]: permit to work, lockout and tagout before opening a panel, PPE, and a site escort.
- Pick enclosures with the right ingress rating (IP rating, IEC 60529) for dust and wash-down areas, and do not install in a hazardous (explosive) area without a certified device and the site's approval.
- Mount sensors so they cannot fall into moving machinery; route cables away from drives and heat; label every device with its `device_id`.
- Power the gateway from a UPS or the site's protected supply, so a power dip does not lose readings or corrupt the landing database.

## 8. Week-1 commissioning checklist

- [ ] Device sheet: every device with id, name, location, signal, register or tag, scaling, unit, sample period
- [ ] Each reading checked against a local display or handheld meter (3 spot checks per device type)
- [ ] Time sync (NTP) on PLC, gateway and database host; `ts` in UTC
- [ ] Broker on TLS with a login per gateway; no internet exposure
- [ ] Readings, device and summary tables created with keys; summary under the DMS row cap
- [ ] Read-only DMS login on summary, device and business tables only
- [ ] One end-to-end test: a known event (machine stopped 10 minutes) shows up correctly in the summary table
- [ ] Steward signs the meaning of each metric (for example "kWh is the meter's import register, not net")

## Sources

1. Modbus Organization, Modbus Application Protocol Specification V1.1b3 (port 502, function codes). https://www.modbus.org/modbus-specifications
2. IANA Service Name and Transport Protocol Port Number Registry: `mbap` 502, `mbap-s` 802, `opcua-tcp` 4840, `mqtt` 1883, `secure-mqtt` 8883. https://www.iana.org/assignments/service-names-port-numbers/service-names-port-numbers.xhtml
3. OASIS, MQTT Version 5.0. https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html
4. MQTT.org. https://mqtt.org/
5. OPC Foundation, OPC Unified Architecture. https://opcfoundation.org/about/opc-technologies/opc-ua/
6. OPC Foundation, UA Online Reference. https://reference.opcfoundation.org/
7. NIST SP 800-82 Rev. 3, Guide to Operational Technology (OT) Security. https://csrc.nist.gov/pubs/sp/800/82/r3/final
8. ISA, ISA/IEC 62443 Series of Standards. https://www.isa.org/standards-and-publications/isa-standards/isa-iec-62443-series-of-standards
9. Eclipse Sparkplug specification. https://sparkplug.eclipse.org/specification/
10. ODVA, EtherNet/IP. https://www.odva.org/technology-standards/key-technologies/ethernet-ip/
11. Timescale, Hypertables. https://docs.timescale.com/use-timescale/latest/hypertables/
12. Node-RED documentation. https://nodered.org/docs/
13. node-red-contrib-modbus. https://flows.nodered.org/node/node-red-contrib-modbus
14. Telegraf Modbus input plugin. https://github.com/influxdata/telegraf/tree/master/plugins/inputs/modbus
15. Telegraf OPC UA input plugin. https://github.com/influxdata/telegraf/tree/master/plugins/inputs/opcua
16. Telegraf MQTT consumer input plugin. https://github.com/influxdata/telegraf/tree/master/plugins/inputs/mqtt_consumer
17. Telegraf PostgreSQL output plugin. https://github.com/influxdata/telegraf/tree/master/plugins/outputs/postgresql
18. Eclipse Mosquitto documentation. https://mosquitto.org/documentation/
19. Inductive Automation, Ignition SQL Bridge module. https://inductiveautomation.com/ignition/modules/sql-bridge
20. pymodbus. https://github.com/pymodbus-dev/pymodbus
21. opcua-asyncio. https://github.com/FreeOpcUa/opcua-asyncio
22. Eclipse Paho MQTT Python client. https://github.com/eclipse/paho.mqtt.python
23. Timescale, Continuous aggregates. https://docs.timescale.com/use-timescale/latest/continuous-aggregates/
24. CISA, Industrial Control Systems. https://www.cisa.gov/topics/industrial-control-systems
25. CISA, Primary Mitigations to Reduce Cyber Threats to Operational Technology. https://www.cisa.gov/resources-tools/resources/primary-mitigations-reduce-cyber-threats-operational-technology
26. Suruhanjaya Tenaga (Energy Commission Malaysia). https://www.st.gov.my/
27. Department of Occupational Safety and Health Malaysia (DOSH). https://www.dosh.gov.my/

Links were checked on 2 Dec 2026. The DOSH site did not answer that day; confirm the current regulations with the customer's safety officer.
