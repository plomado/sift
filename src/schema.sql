BEGIN;
CREATE TABLE sources(alias TEXT PRIMARY KEY,root TEXT UNIQUE NOT NULL,device TEXT NOT NULL,
    running INTEGER NOT NULL,last_complete TEXT,report TEXT);
CREATE TABLE assets(hash TEXT PRIMARY KEY, media TEXT,policy TEXT,captured TEXT,lat REAL,lon REAL);
CREATE TABLE files(alias TEXT REFERENCES sources,path TEXT,stamp TEXT,hash TEXT,error TEXT,
    generation INTEGER,present INTEGER,PRIMARY KEY(alias,path));
CREATE INDEX by_hash ON files(hash,present);
CREATE TABLE observations(hash TEXT NOT NULL,alias TEXT NOT NULL REFERENCES sources,path TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('current','historical')),
    first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,last_generation INTEGER NOT NULL,
    PRIMARY KEY(hash,alias,path));
CREATE INDEX obs_by_hash ON observations(hash,status);
CREATE INDEX obs_by_loc ON observations(alias,path,status);
CREATE TABLE asset_attributes(hash TEXT NOT NULL REFERENCES assets,attribute TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('populated','not_applicable','failed')),
    extractor TEXT NOT NULL,updated_at TEXT NOT NULL,detail TEXT,
    plugin_id TEXT NOT NULL DEFAULT '',plugin_version TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(hash,attribute));
CREATE TABLE segments(id INTEGER PRIMARY KEY,hash TEXT REFERENCES assets,hit TEXT UNIQUE,
    locator TEXT,kinds TEXT,method TEXT,evidence TEXT,vector BLOB,
    plugin_id TEXT NOT NULL DEFAULT '',plugin_version TEXT NOT NULL DEFAULT '',
    vector_plugin_version TEXT);
CREATE INDEX parts ON segments(hash);
CREATE TABLE plugin_records(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT NOT NULL REFERENCES assets,
    plugin_id TEXT NOT NULL,
    plugin_version TEXT NOT NULL,
    locator TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ok','empty','failed','not_applicable')),
    metadata_json TEXT NOT NULL,
    text_body TEXT NOT NULL DEFAULT '',
    kinds TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    produced_at TEXT NOT NULL,
    UNIQUE(hash,plugin_id,locator));
CREATE INDEX plugin_records_by_hash ON plugin_records(hash,plugin_id);
CREATE INDEX plugin_records_by_plugin_ver ON plugin_records(plugin_id,plugin_version);
CREATE VIRTUAL TABLE words USING fts5(body);
CREATE TABLE revision(n INTEGER);
INSERT INTO revision VALUES (0);
CREATE TABLE runtime_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,
    at TEXT NOT NULL,level TEXT NOT NULL CHECK(level IN ('info','debug','warn','error')),
    stage TEXT NOT NULL,source TEXT,path TEXT,asset_id TEXT,message TEXT NOT NULL,detail TEXT);
CREATE INDEX logs_by_run ON runtime_logs(run_id,id);
CREATE INDEX logs_by_level ON runtime_logs(level,id);
PRAGMA user_version=4;
COMMIT;
