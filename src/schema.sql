BEGIN;
CREATE TABLE sources(alias TEXT PRIMARY KEY,root TEXT UNIQUE NOT NULL,device TEXT NOT NULL,
    running INTEGER NOT NULL,last_complete TEXT,report TEXT);
CREATE TABLE assets(hash TEXT PRIMARY KEY, media TEXT,policy TEXT,captured TEXT,lat REAL,lon REAL);
CREATE TABLE files(alias TEXT REFERENCES sources,path TEXT,stamp TEXT,hash TEXT,error TEXT,
    generation INTEGER,present INTEGER,PRIMARY KEY(alias,path));
CREATE INDEX by_hash ON files(hash,present);
CREATE TABLE segments(id INTEGER PRIMARY KEY,hash TEXT REFERENCES assets,hit TEXT UNIQUE,
    locator TEXT,kinds TEXT,method TEXT,evidence TEXT,vector BLOB);
CREATE INDEX parts ON segments(hash);
CREATE VIRTUAL TABLE words USING fts5(body);
CREATE TABLE revision(n INTEGER);
INSERT INTO revision VALUES (0);
PRAGMA user_version=1;
COMMIT;
