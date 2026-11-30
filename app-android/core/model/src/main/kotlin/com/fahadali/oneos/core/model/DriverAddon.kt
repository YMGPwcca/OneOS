package com.fahadali.oneos.core.model

import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.util.zip.Inflater

/** Inspects NGPUADD2 without extracting or executing anything. Not trust admission. */
object DriverAddon {
    const val MAX_FILE = 64L * 1024 * 1024
    private const val MAX_EXPANDED = 256L * 1024 * 1024
    private const val PREFIX = "addons/NativeAdrenoMetal.bundle/"
    private const val PUBLISH = "addons/NativeAdrenoMetal.publish"
    data class Entry(val bytes: Long, val sha256: String, val header: ByteArray)
    data class Info(val target: String, val manifest: String, val entries: Map<String, Entry>)

    fun sha256(file: File): String = file.inputStream().use { stream ->
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(65536)
        while (true) {
            val n = stream.read(buffer)
            if (n < 0) break
            digest.update(buffer, 0, n)
        }
        digest.digest().hex()
    }
    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }
    private fun RandomAccessFile.bytes(n: Int) = ByteArray(n).also { readFully(it) }
    private fun RandomAccessFile.u32() = Integer.reverseBytes(readInt()).toLong() and 0xffffffffL
    private fun RandomAccessFile.u64() = java.lang.Long.reverseBytes(readLong())
    private fun RandomAccessFile.padding(size: Long) {
        val n = ((8 - size % 8) % 8).toInt()
        require(bytes(n).all { it == 0.toByte() }) { "Invalid addon padding" }
    }
    private fun checkMachO(entry: Entry, kind: Int) {
        require(entry.header.size >= 32) { "Truncated Mach-O" }
        val b = ByteBuffer.wrap(entry.header).order(ByteOrder.LITTLE_ENDIAN)
        require(b.int == 0xfeedfacf.toInt() && b.int == 0x0100000c && (b.int and 0x00ffffff) == 2 && b.int == kind) {
            "Expected thin arm64e Mach-O, not an Android/Linux ELF driver"
        }
    }
    fun inspect(file: File): Info = RandomAccessFile(file, "r").use { input ->
        val length = input.length()
        require(length in 24..MAX_FILE) { "Driver addon exceeds 64 MiB or is truncated" }
        require(input.bytes(8).contentEquals("NGPUADD2".toByteArray(Charsets.US_ASCII))) { "Not a OneiOS GPU addon" }
        val count = input.u32()
        require(count in 5..128 && input.u32() == 0L && input.u64() == length) { "Invalid addon header" }
        var expanded = 0L
        val entries = linkedMapOf<String, Entry>()
        val small = mutableMapOf<String, String>()
        val seen = hashSetOf<String>()
        val packed = ByteArray(65536)
        val unpacked = ByteArray(65536)
        repeat(count.toInt()) {
            val nameBytes = input.u32()
            val mode = input.u32()
            val raw = input.u64()
            val compressed = input.u64()
            require(nameBytes in 2..160 && mode in setOf(420L, 493L) && raw in 0..MAX_EXPANDED && compressed in 1..MAX_FILE) { "Invalid addon entry" }
            expanded += raw
            require(expanded <= MAX_EXPANDED) { "Expanded addon exceeds 256 MiB" }
            val bytes = input.bytes(nameBytes.toInt())
            require(bytes.last() == 0.toByte() && bytes.dropLast(1).all { it.toInt() in 33..126 }) { "Invalid addon name" }
            val name = String(bytes, 0, bytes.size - 1, Charsets.US_ASCII)
            require(name == PUBLISH || name.startsWith(PREFIX) && name.removePrefix(PREFIX).split('/').all { part ->
                part.isNotEmpty() && part != "." && part != ".." && '\\' !in part
            }) { "Unexpected addon path" }
            require(seen.add(name)) { "Duplicate addon path" }
            input.padding(nameBytes)
            require(compressed <= length - input.filePointer) { "Truncated addon entry" }
            val short = name == PUBLISH || name == PREFIX + "oneios-target" || name == PREFIX + "oneios-driver.json"
            val maxHead = if (short) 65536 else 32
            require(!short || raw <= maxHead) { "Oversized driver metadata" }
            val head = ByteArray(minOf(raw, maxHead.toLong()).toInt())
            val digest = MessageDigest.getInstance("SHA-256")
            val inflater = Inflater()
            var remaining = compressed
            var total = 0L
            try {
                while (!inflater.finished()) {
                    if (inflater.needsInput()) {
                        require(remaining > 0) { "Truncated zlib stream" }
                        val n = minOf(remaining, packed.size.toLong()).toInt()
                        input.readFully(packed, 0, n)
                        remaining -= n
                        inflater.setInput(packed, 0, n)
                    }
                    val n = inflater.inflate(unpacked)
                    require(n > 0 || inflater.finished() || (inflater.needsInput() && !inflater.needsDictionary())) { "Invalid zlib stream" }
                    require(n <= raw - total) { "Expanded addon entry exceeds declared size" }
                    digest.update(unpacked, 0, n)
                    val keep = minOf(n.toLong(), maxOf(0, head.size - total)).toInt()
                    if (keep > 0) unpacked.copyInto(head, total.toInt(), 0, keep)
                    total += n
                }
                require(total == raw && remaining == 0L && inflater.remaining == 0) { "Addon entry length mismatch" }
            } finally { inflater.end() }
            input.padding(compressed)
            if (short) small[name] = head.toString(Charsets.UTF_8)
            if (name.startsWith(PREFIX)) entries[name.removePrefix(PREFIX)] = Entry(raw, digest.digest().hex(), head)
        }
        require(input.filePointer == length && small[PUBLISH] == "1\n") { "Incomplete addon or trailing data" }
        val target = small[PREFIX + "oneios-target"]?.trim() ?: error("Missing guest target")
        require(target == "iPhone18,2 24A446") { "This OneOS build only inspects drivers for iPhone18,2 24A446" }
        val manifest = small[PREFIX + "oneios-driver.json"] ?: error("Missing driver manifest")
        checkMachO(entries["NativeAdrenoMetal"] ?: error("Missing Metal plugin"), 8)
        checkMachO(entries["libvulkan_freedreno.dylib"] ?: error("Missing Turnip driver"), 6)
        Info(target, manifest, entries)
    }
}
