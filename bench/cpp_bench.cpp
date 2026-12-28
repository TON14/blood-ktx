#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>
#include "transcoder/basisu_transcoder.h"

namespace {

// Minimal self-contained FIPS 180-4 SHA-256 for exact parity verification.
struct Sha256 {
    uint32_t h[8] = {
        0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
        0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u,
    };
    uint8_t buf[64]{};
    size_t buf_len = 0;
    uint64_t total_len = 0;

    static uint32_t rotr(uint32_t x, uint32_t n) { return (x >> n) | (x << (32 - n)); }

    void compress(const uint8_t* p) {
        static constexpr uint32_t k[64] = {
            0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
            0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
            0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
            0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
            0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
            0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
            0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
            0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u,
        };
        uint32_t w[64];
        for (int i = 0; i < 16; ++i) {
            w[i] = (uint32_t(p[i * 4]) << 24) | (uint32_t(p[i * 4 + 1]) << 16) |
                   (uint32_t(p[i * 4 + 2]) << 8) | uint32_t(p[i * 4 + 3]);
        }
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3];
        uint32_t e = h[4], f = h[5], g = h[6], hh = h[7];
        for (int i = 0; i < 64; ++i) {
            uint32_t s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            uint32_t ch = (e & f) ^ ((~e) & g);
            uint32_t t1 = hh + s1 + ch + k[i] + w[i];
            uint32_t s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            uint32_t t2 = s0 + maj;
            hh = g; g = f; f = e; e = d + t1;
            d = c; c = b; b = a; a = t1 + t2;
        }
        h[0] += a; h[1] += b; h[2] += c; h[3] += d;
        h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    }

    void update(const uint8_t* data, size_t len) {
        total_len += len;
        while (len > 0) {
            size_t take = std::min(len, size_t(64) - buf_len);
            std::memcpy(buf + buf_len, data, take);
            buf_len += take;
            data += take;
            len -= take;
            if (buf_len == 64) {
                compress(buf);
                buf_len = 0;
            }
        }
    }

    std::string hex() {
        uint64_t bits = total_len * 8;
        uint8_t pad = 0x80;
        update(&pad, 1);
        uint8_t zero = 0;
        while (buf_len != 56) update(&zero, 1);
        uint8_t len_be[8];
        for (int i = 0; i < 8; ++i) len_be[7 - i] = uint8_t(bits >> (i * 8));
        std::memcpy(buf + 56, len_be, 8);
        compress(buf);
        static constexpr char hexchars[] = "0123456789abcdef";
        std::string out(64, '0');
        for (int i = 0; i < 8; ++i) {
            for (int j = 0; j < 4; ++j) {
                uint8_t byte = uint8_t(h[i] >> ((3 - j) * 8));
                out[(i * 4 + j) * 2] = hexchars[byte >> 4];
                out[(i * 4 + j) * 2 + 1] = hexchars[byte & 15];
            }
        }
        return out;
    }
};

struct Job {
    std::string id;
    std::string suite;
    std::vector<uint8_t> data;
    uint32_t level = 0;
    uint64_t out_bytes = 0;
};

double median_vec(std::vector<double> v) {
    std::sort(v.begin(), v.end());
    size_t n = v.size();
    if (n == 0) return 0.0;
    return (n % 2 == 1) ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]);
}

bool decode_one(const Job& job, std::vector<uint8_t>& out, uint32_t& out_w, uint32_t& out_h) {
    basist::ktx2_transcoder tc;
    if (!tc.init(job.data.data(), static_cast<uint32_t>(job.data.size()))) return false;
    if (!tc.start_transcoding()) return false;
    basist::ktx2_image_level_info li;
    if (!tc.get_image_level_info(li, job.level, 0, 0)) return false;
    size_t pix = static_cast<size_t>(li.m_orig_width) * static_cast<size_t>(li.m_orig_height);
    if ((li.m_orig_height != 0 && pix / li.m_orig_height != li.m_orig_width) ||
        pix > std::numeric_limits<uint32_t>::max() ||
        pix > std::numeric_limits<size_t>::max() / 4) {
        return false;
    }
    out.resize(pix * 4);
    if (!tc.transcode_image_level(
            job.level, 0, 0, out.data(), static_cast<uint32_t>(pix),
            basist::transcoder_texture_format::cTFRGBA32)) {
        return false;
    }
    out_w = li.m_orig_width;
    out_h = li.m_orig_height;
    return true;
}

} // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: cpp_bench <manifest.tsv> <warmup> <iters>\n");
        return 2;
    }
    const char* manifest_path = argv[1];
    int warmup = std::atoi(argv[2]);
    int iters = std::atoi(argv[3]);
    if (warmup < 0 || iters <= 0) {
        fprintf(stderr, "invalid warmup/iters\n");
        return 2;
    }

    std::ifstream in(manifest_path);
    if (!in) {
        fprintf(stderr, "failed to open manifest: %s\n", manifest_path);
        return 1;
    }

    std::vector<Job> jobs;
    std::string line;
    while (std::getline(in, line)) {
        if (line.empty()) continue;
        std::istringstream ss(line);
        std::string id, suite, path;
        uint32_t level = 0;
        if (!std::getline(ss, id, '\t') || !std::getline(ss, suite, '\t') ||
            !std::getline(ss, path, '\t') || !(ss >> level)) {
            fprintf(stderr, "bad manifest line: %s\n", line.c_str());
            return 1;
        }
        std::ifstream f(path, std::ios::binary | std::ios::ate);
        if (!f) {
            fprintf(stderr, "failed to read: %s\n", path.c_str());
            return 1;
        }
        std::streamsize sz = f.tellg();
        if (sz < 0 || static_cast<uint64_t>(sz) > std::numeric_limits<uint32_t>::max()) {
            fprintf(stderr, "invalid file size: %s\n", path.c_str());
            return 1;
        }
        f.seekg(0, std::ios::beg);
        std::vector<uint8_t> buf(static_cast<size_t>(sz));
        if (sz > 0 && !f.read(reinterpret_cast<char*>(buf.data()), sz)) {
            fprintf(stderr, "short read: %s\n", path.c_str());
            return 1;
        }
        jobs.push_back(Job{id, suite, std::move(buf), level, 0});
    }

    basist::basisu_transcoder_init();
    std::vector<uint8_t> scratch;
    std::vector<std::string> hashes(jobs.size());
    uint64_t total_bytes = 0, uastc_bytes = 0, etc1s_bytes = 0;

    // Warmup + SHA-256 capture
    for (int w = 0; w < std::max(1, warmup); ++w) {
        total_bytes = uastc_bytes = etc1s_bytes = 0;
        for (size_t i = 0; i < jobs.size(); ++i) {
            uint32_t ow = 0, oh = 0;
            if (!decode_one(jobs[i], scratch, ow, oh)) {
                fprintf(stderr, "decode failed: %s\n", jobs[i].id.c_str());
                return 1;
            }
            jobs[i].out_bytes = scratch.size();
            total_bytes += scratch.size();
            if (jobs[i].suite == "ktx2_uastc_zstd") uastc_bytes += scratch.size();
            else if (jobs[i].suite == "ktx2_etc1s_basislz") etc1s_bytes += scratch.size();
            if (w == 0) {
                Sha256 s;
                s.update(scratch.data(), scratch.size());
                hashes[i] = s.hex();
            }
        }
    }

    std::vector<double> total_ms, uastc_ms, etc1s_ms;
    total_ms.reserve(iters);
    uastc_ms.reserve(iters);
    etc1s_ms.reserve(iters);
    volatile uint64_t sink = 0;

    for (int it = 0; it < iters; ++it) {
        double tu = 0.0, te = 0.0;
        auto t0 = std::chrono::steady_clock::now();
        for (size_t i = 0; i < jobs.size(); ++i) {
            auto j0 = std::chrono::steady_clock::now();
            uint32_t ow = 0, oh = 0;
            if (!decode_one(jobs[i], scratch, ow, oh)) {
                fprintf(stderr, "decode failed on iter %d: %s\n", it, jobs[i].id.c_str());
                return 1;
            }
            auto j1 = std::chrono::steady_clock::now();
            double ms = std::chrono::duration<double, std::milli>(j1 - j0).count();
            if (jobs[i].suite == "ktx2_uastc_zstd") tu += ms;
            else if (jobs[i].suite == "ktx2_etc1s_basislz") te += ms;
            if (!scratch.empty()) sink += scratch[0] + scratch[scratch.size() - 1];
        }
        auto t1 = std::chrono::steady_clock::now();
        total_ms.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
        uastc_ms.push_back(tu);
        etc1s_ms.push_back(te);
    }

    (void)sink;
    printf("SUMMARY\t%.4f\t%llu\t%.4f\t%llu\t%.4f\t%llu\n",
           median_vec(total_ms), static_cast<unsigned long long>(total_bytes),
           median_vec(uastc_ms), static_cast<unsigned long long>(uastc_bytes),
           median_vec(etc1s_ms), static_cast<unsigned long long>(etc1s_bytes));
    for (size_t i = 0; i < jobs.size(); ++i) {
        printf("HASH\t%s\t%s\n", jobs[i].id.c_str(), hashes[i].c_str());
    }
    return 0;
}
