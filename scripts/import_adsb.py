import datetime as dt
import gzip, json, os, pathlib, re, subprocess, tarfile, tempfile, hashlib
from collections import defaultdict

FLIGHTS=set("DTA745 DTA746 DTA747 DTA748 DTA749 DTA750 SAA222 SAA223 SAA280 SAA281 SAA7080 SAA7081 TAM8058 TAM8059 LAN800 LAN801 LAN804 LAN805 LAN806 LAN807 LAN8058 LAN8059 ANZ30 ANZ31 ANZ161 ANZ162 ANZ175 ANZ176 ANZ177 ANZ178 ANZ3180 ANZ3181 VOZ5020 VOZ5021 MAU440 MAU441 QFA27 QFA28 QFA63 QFA64 QFA321 QFA322 QFA5027 QFA5028".split())

def extract(day, archive, source):
    points=defaultdict(set)
    seen=0
    start=dt.datetime.combine(day,dt.time(),dt.timezone.utc).timestamp()
    with tarfile.open(archive,"r|*") as tar:
        for member in tar:
            if not member.isfile() or not re.search(r'trace.*\.json(?:\.gz)?$',member.name): continue
            raw=tar.extractfile(member).read()
            if raw[:2]==b'\x1f\x8b': raw=gzip.decompress(raw)
            obj=json.loads(raw)
            if not isinstance(obj.get("trace"),list): continue
            seen+=1
            callsign=""
            for row in obj["trace"]:
                if len(row)<9: continue
                info=row[8]
                if isinstance(info,dict) and "flight" in info:
                    callsign=str(info["flight"] or "").strip().upper()
                if callsign not in FLIGHTS: continue
                t=obj["timestamp"]+row[0]
                lat,lon=row[1:3]
                if not start<=t<start+86400 or not isinstance(lat,(int,float)) or not isinstance(lon,(int,float)) or not -90<=lat<=90 or not -180<=lon<=180: continue
                points[(callsign,str(obj.get("icao","unknown")))].add((t,lat,lon))
    if not seen: raise RuntimeError("No recognized readsb trace files; archive format needs review")
    # Index once by callsign; retain the existing aircraft and timestamp ordering.
    by_flight=defaultdict(list)
    for (flight,icao), rows in sorted(points.items()):
        for t,lat,lon in sorted(rows):
            by_flight[flight].append({"type":"Feature","geometry":{"type":"Point","coordinates":[lon,lat]},"properties":{"flight":flight,"icao":icao,"timestamp":t}})
    total=sum(map(len,by_flight.values()))
    out=pathlib.Path("data")/str(day)
    out.mkdir(parents=True,exist_ok=True)
    for flight in sorted(FLIGHTS):
        f=by_flight.get(flight)
        if f:
            (out/(flight+".geojson")).write_text(json.dumps({"type":"FeatureCollection","features":f},separators=(",",":")))
    # Remove obsolete configured-flight files only after successful extraction.
    for flight in FLIGHTS - set(by_flight):
        (out/(flight+".geojson")).unlink(missing_ok=True)
    (out/"manifest.json").write_text(json.dumps({"date":str(day),"source":source,"license":"ODbL-1.0","trace_files":seen,"points":total,"matched_callsigns":sorted(by_flight)},indent=2))
    print(day,seen,total)

def complete_day(day):
    """Only skip a date if its manifest and all listed point files agree."""
    out=pathlib.Path("data")/str(day)
    try:
        manifest=json.loads((out/"manifest.json").read_text())
        names=manifest["matched_callsigns"]
        if manifest["date"]!=str(day) or manifest["license"]!="ODbL-1.0" or manifest["trace_files"]<=0:
            return False
        if not isinstance(names,list) or len(set(names))!=len(names) or not set(names)<=FLIGHTS:
            return False
        if {p.stem for p in out.glob("*.geojson")} & FLIGHTS != set(names):
            return False
        total=0
        for name in names:
            obj=json.loads((out/(name+".geojson")).read_text())
            if obj["type"]!="FeatureCollection" or not isinstance(obj["features"],list) or not obj["features"]:
                return False
            for feature in obj["features"]:
                if feature["geometry"]["type"]!="Point" or feature["properties"]["flight"]!=name:
                    return False
                coords=feature["geometry"]["coordinates"]
                if not isinstance(coords,list) or len(coords)!=2:
                    return False
                lon,lat=coords
                t=feature["properties"]["timestamp"]
                start=dt.datetime.combine(day,dt.time(),dt.timezone.utc).timestamp()
                if any(type(v) not in (int,float) for v in (lon,lat,t)):
                    return False
                if not (-180<=lon<=180 and -90<=lat<=90 and start<=t<start+86400):
                    return False
            total+=len(obj["features"])
        return total==manifest["points"]
    except (OSError, ValueError, KeyError, TypeError):
        return False

def main():
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=14)
    p.add_argument("--end",default=str(dt.datetime.now(dt.timezone.utc).date()-dt.timedelta(days=1)))
    args=p.parse_args()
    if not 1<=args.days<=14: p.error("days must be 1–14")
    end=dt.date.fromisoformat(args.end)
    failures=[]
    for i in reversed(range(args.days)):
        day=end-dt.timedelta(days=i)
        if complete_day(day): continue
        repo=f"adsblol/globe_history_{day.year}"
        tag=f"v{day:%Y.%m.%d}-planes-readsb-prod-0"
        try:
            release=json.loads(subprocess.check_output(["gh","api",f"repos/{repo}/releases/tags/{tag}"]))
            assets=sorted([a for a in release["assets"] if re.fullmatch(re.escape(tag)+r"\.tar(?:\.[a-z]+)?",a["name"])],key=lambda a:a["name"])
            if not assets: raise RuntimeError("No archive assets")
            with tempfile.TemporaryDirectory() as tmp:
                archive=pathlib.Path(tmp)/"day.tar"
                with archive.open("wb") as dest:
                    for a in assets:
                        part=pathlib.Path(tmp)/a["name"]
                        subprocess.run(["curl","-fL","--retry","3","-o",str(part),a["browser_download_url"]],check=True)
                        if part.stat().st_size!=a["size"]: raise RuntimeError("Asset size mismatch")
                        if a.get("digest","").startswith("sha256:"):
                            with part.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest()
                            if digest!=a["digest"][7:]: raise RuntimeError("Asset checksum mismatch")
                        with part.open("rb") as f:
                            import shutil
                            shutil.copyfileobj(f,dest)
                        part.unlink()
                extract(day,archive,release["html_url"])
        except Exception as exc:
            failures.append(str(day)); print("FAILED",day,exc,flush=True)
    if failures: raise SystemExit("Incomplete dates: "+", ".join(failures))

if __name__=="__main__": main()
