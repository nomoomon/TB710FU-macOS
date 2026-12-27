#!/usr/bin/ruby
# Run as the console user on the tablet with /usr/bin/ruby --disable=gems.
# No application launch, settings changes or persistent files. Do not emit IDs.
require "fiddle"

int = Fiddle::TYPE_INT
ptr = Fiddle::TYPE_VOIDP
lib = Fiddle::Handle::DEFAULT
pipe2 = Fiddle::Function.new(lib["pipe2"], [ptr, int], int)
getattrlist = Fiddle::Function.new(lib["getattrlist"],
                                  [ptr, ptr, ptr, Fiddle::TYPE_SIZE_T, Fiddle::TYPE_LONG], int)
fsgetpath = Fiddle::Function.new(lib["fsgetpath"],
                                [ptr, Fiddle::TYPE_SIZE_T, ptr, Fiddle::TYPE_LONG_LONG], Fiddle::TYPE_SSIZE_T)

def check_pair(call, flags)
  # Keep invalid descriptors out of IO.for_fd, especially R17's pair of zeros.
  pair = Fiddle::Pointer.malloc(8, Fiddle::RUBY_FREE)
  pair[0,8] = [-1, -1].pack("i2")
  return 0 unless call.call(pair, flags).zero?
  r, w = pair[0,8].unpack("i2")
  return 0 unless r > 2 && w > 2 && r != w
  reader, writer = [r, w].map { |fd| IO.for_fd(fd) }
  begin
    return 0 unless reader.stat.pipe? && writer.stat.pipe?
    return 0 if flags != 0 && !(reader.close_on_exec? && writer.close_on_exec?)
    writer.write_nonblock("t") == 1 && reader.read_nonblock(1) == "t" ? 1 : 0
  ensure
    reader.close
    writer.close
  end
rescue SystemCallError, IOError, ArgumentError
  0
end

def volume_id(call, path)
  # ATTR_CMN_RETURNED_ATTRS, ATTR_VOL_INFO | ATTR_VOL_UUID, bsd/sys/attr.h.
  query = [5, 0, 0x80000000, 0x80040000, 0, 0, 0].pack("S2I5")
  buffer = Fiddle::Pointer.malloc(128, Fiddle::RUBY_FREE)
  return nil unless call.call(path, query, buffer, 128, 0).zero?
  fields = buffer[0,24].unpack("I6")
  return nil if fields[0] < 40 || (fields[2] & 0x40000).zero?
  id = buffer[24,16]
  id unless id.bytes.all?(&:zero?)
end

def object_id(call, path)
  # ATTR_CMN_FSID and ATTR_CMN_FILEID, returned on 4-byte boundaries.
  query = [5, 0, 0x02000004, 0, 0, 0, 0].pack("S2I5")
  buf = Fiddle::Pointer.malloc(64, Fiddle::RUBY_FREE)
  return nil unless call.call(path, query, buf, 64, 0).zero?
  size, fsid, kind, ino = buf[0,20].unpack("I3Q")
  [fsid, kind, ino] if size >= 20
end

def index_check(name, paths, attr, resolve)
  direct = by_id = 0
  paths.each do |path|
    object = object_id(attr, path)
    next unless object
    fsid, kind, ino = object
    buf = Fiddle::Pointer.malloc(4096, Fiddle::RUBY_FREE)
    # Pass the same 64 bits even if the object number exceeds INT64_MAX.
    if resolve.call(buf, 4096, [fsid, kind].pack("I2"), [ino].pack("Q").unpack1("q")) > 0
      direct += 1 if File.identical?(path, buf.to_s)
    end
    alias_path = "/.vol/#{fsid}/#{ino}"
    by_id += 1 if object_id(attr, alias_path) == object && File.identical?(path, alias_path)
  end
  puts "#{name}_count=#{paths.size}", "#{name}_fsgetpath_ok=#{direct}", "#{name}_volfs_ok=#{by_id}"
  !paths.empty? && direct == paths.size && by_id == paths.size
end

simple = check_pair(pipe2, 0)
flagged = check_pair(pipe2, 0x01000000 | 4) # O_CLOEXEC | O_NONBLOCK
puts "pipe2_roundtrip=#{simple}"
puts "pipe2_flagged_roundtrip=#{flagged}"

paths = IO.popen(["/sbin/mount"], "r") do |input|
  input.each_line.map { |line| line[/ on (\/(?:System|Library|usr)(?:\/[^ ]*)?) \(bindfs[,)]/, 1] }.compact.uniq
end
abort "mount query failed" unless $?.success?
ids = paths.map { |path| volume_id(getattrlist, path) }.compact
control = volume_id(getattrlist, "/System/Volumes/Data")
puts "system_bindfs_count=#{paths.size}"
puts "system_bindfs_with_id=#{ids.size}"
puts "system_bindfs_distinct_ids=#{ids.uniq.size}"
puts "normal_volume_id_present=#{control ? 1 : 0}"
apps = ["Calculator", "TextEdit", "App Store"].map { |s| "/System/Applications/#{s}.app" }
system_ok = index_check("system_apps", apps.select { |p| File.directory?(p) }, getattrlist, fsgetpath)
data_ok = index_check("data_apps", ["/Applications", "/System/Volumes/Data/Applications"], getattrlist, fsgetpath)
exit(simple == 1 && flagged == 1 && control && !paths.empty? &&
     ids.uniq.size == paths.size && !ids.include?(control) && system_ok && data_ok ? 0 : 1)
