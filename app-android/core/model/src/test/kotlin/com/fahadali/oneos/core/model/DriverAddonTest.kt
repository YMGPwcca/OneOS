package com.fahadali.oneos.core.model

import org.junit.Test
import org.junit.Assert.*
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.DeflaterOutputStream

class DriverAddonTest {
    private val prefix = "addons/NativeAdrenoMetal.bundle/"
    private fun header(vararg ints: Int) = ByteBuffer.allocate(ints.size * 4)
        .order(ByteOrder.LITTLE_ENDIAN).apply { ints.forEach { putInt(it) } }.array()
    private fun mach(kind: Int) = header(0xfeedfacf.toInt(), 0x100000c, 2, kind, 0, 0, 0, 0)
    private fun padded(data: ByteArray) = data + ByteArray((8 - data.size % 8) % 8)
    private fun addon(overrides: Map<String, ByteArray> = emptyMap(), extra: List<Pair<String, ByteArray>> = emptyList()): ByteArray {
        val files = linkedMapOf(
            prefix + "NativeAdrenoMetal" to mach(8),
            prefix + "libvulkan_freedreno.dylib" to mach(6),
            prefix + "oneios-target" to "iPhone18,2 24A446\n".toByteArray(),
            prefix + "oneios-driver.json" to "{}".toByteArray(),
            "addons/NativeAdrenoMetal.publish" to "1\n".toByteArray()
        ).apply { putAll(overrides) }.toList() + extra
        val body = ByteArrayOutputStream()
        for ((path, data) in files) {
            val name = path.toByteArray() + byteArrayOf(0)
            val z = ByteArrayOutputStream().also { DeflaterOutputStream(it).use { out -> out.write(data) } }.toByteArray()
            body.write(header(name.size, 420, data.size, 0, z.size, 0))
            body.write(padded(name)); body.write(padded(z))
        }
        return "NGPUADD2".toByteArray() + header(files.size, 0, 24 + body.size(), 0) + body.toByteArray()
    }
    private fun inspect(bytes: ByteArray): DriverAddon.Info {
        val f = File.createTempFile("gpuaddon-", ".tmp")
        try { f.writeBytes(bytes); return DriverAddon.inspect(f) } finally { f.delete() }
    }
    @Test fun validAndMalformedPackages() {
        val valid = addon()
        assertEquals("iPhone18,2 24A446", inspect(valid).target)
        assertEquals(4, inspect(valid).entries.size)
        val invalid = listOf(
            addon(mapOf(prefix + "libvulkan_freedreno.dylib" to byteArrayOf(127, 69, 76, 70) + ByteArray(40))),
            addon(extra = listOf(prefix + "../escape" to byteArrayOf(1))),
            addon(extra = listOf(prefix + "oneios-target" to byteArrayOf(1))),
            addon(mapOf(prefix + "oneios-target" to "other".toByteArray())),
            valid.copyOf(valid.size - 5), valid + byteArrayOf(0)
        )
        invalid.forEach { assertTrue(runCatching { inspect(it) }.isFailure) }
    }
}
