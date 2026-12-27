cd /root/routes/osrm || exit 1
I=ghcr.io/project-osrm/osrm-backend:latest
docker run --rm -v /root/routes/osrm:/osrm --entrypoint sh $I -c '
sed "/access_tags_hierarchy = Sequence/,/}/s/.motorcar./\"motorcycle\"/; /restrictions = Sequence/,/}/s/.motorcar./\"motorcycle\"/" /opt/car.lua > /opt/bike.lua
grep -n "\"motorcycle\"" /opt/bike.lua
osrm-extract -p /opt/bike.lua /osrm/karachi.osm.pbf 2>&1 | tail -1
osrm-partition /osrm/karachi.osrm 2>&1 | tail -1
osrm-customize /osrm/karachi.osrm 2>&1 | tail -1'
rm -f bike.lua pakistan.osm.pbf
ls | wc -l; du -sh .
