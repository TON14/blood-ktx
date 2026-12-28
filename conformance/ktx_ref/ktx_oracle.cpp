#include <cctype>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <vector>
#include "transcoder/basisu_transcoder.h"

int main(int argc, char** argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: ktx_oracle <in.ktx2> <out.bin> [level]\n");
        return 2;
    }
    FILE* f = fopen(argv[1], "rb");
    if (!f) {
        perror("fopen");
        return 1;
    }
    if (fseek(f, 0, SEEK_END) != 0) {
        perror("fseek");
        fclose(f);
        return 1;
    }
    long sz = ftell(f);
    if (sz < 0 || fseek(f, 0, SEEK_SET) != 0) {
        perror("ftell/fseek");
        fclose(f);
        return 1;
    }
    if (static_cast<uint64_t>(sz) > std::numeric_limits<uint32_t>::max()) {
        fprintf(stderr, "input file too large for ktx2_transcoder\n");
        fclose(f);
        return 1;
    }
    std::vector<uint8_t> data(static_cast<size_t>(sz));
    if (sz > 0 && fread(data.data(), 1, data.size(), f) != data.size()) {
        fprintf(stderr, "fread failed\n");
        fclose(f);
        return 1;
    }
    fclose(f);

    uint32_t level = 0;
    if (argc >= 4) {
        const char* arg = argv[3];
        if (!arg[0] || !std::isdigit(static_cast<unsigned char>(arg[0]))) {
            fprintf(stderr, "invalid level: %s\n", arg);
            return 2;
        }
        errno = 0;
        char* end = nullptr;
        unsigned long parsed = strtoul(arg, &end, 10);
        if (errno != 0 || !end || *end != '\0' || parsed > std::numeric_limits<uint32_t>::max()) {
            fprintf(stderr, "invalid level: %s\n", arg);
            return 2;
        }
        level = static_cast<uint32_t>(parsed);
    }

    basist::basisu_transcoder_init();
    basist::ktx2_transcoder tc;
    if (!tc.init(data.data(), static_cast<uint32_t>(data.size()))) {
        fprintf(stderr, "ktx2 init failed\n");
        return 1;
    }
    if (!tc.start_transcoding()) {
        fprintf(stderr, "start_transcoding failed\n");
        return 1;
    }
    basist::ktx2_image_level_info li;
    if (!tc.get_image_level_info(li, level, 0, 0)) {
        fprintf(stderr, "get_image_level_info failed\n");
        return 1;
    }
    size_t pixel_count = static_cast<size_t>(li.m_orig_width) * static_cast<size_t>(li.m_orig_height);
    if (li.m_orig_height != 0 && pixel_count / li.m_orig_height != li.m_orig_width) {
        fprintf(stderr, "image dimensions overflow\n");
        return 1;
    }
    if (pixel_count > std::numeric_limits<uint32_t>::max() ||
        pixel_count > std::numeric_limits<size_t>::max() / 4) {
        fprintf(stderr, "image byte size overflow\n");
        return 1;
    }
    std::vector<uint8_t> out(pixel_count * 4);
    if (!tc.transcode_image_level(
            level,
            0,
            0,
            out.data(),
            static_cast<uint32_t>(pixel_count),
            basist::transcoder_texture_format::cTFRGBA32)) {
        fprintf(stderr, "transcode_image_level failed\n");
        return 1;
    }
    FILE* fo = fopen(argv[2], "wb");
    if (!fo) {
        perror("fopen out");
        return 1;
    }
    uint32_t hdr[3] = {
        li.m_orig_width,
        li.m_orig_height,
        static_cast<uint32_t>(tc.get_basis_tex_format())
    };
    if (fwrite(hdr, 4, 3, fo) != 3 || (!out.empty() && fwrite(out.data(), 1, out.size(), fo) != out.size())) {
        fprintf(stderr, "fwrite failed\n");
        fclose(fo);
        return 1;
    }
    if (fclose(fo) != 0) {
        perror("fclose out");
        return 1;
    }
    printf("ok %ux%u fmt=%u levels=%u\n",
           li.m_orig_width,
           li.m_orig_height,
           static_cast<uint32_t>(tc.get_basis_tex_format()),
           tc.get_levels());
    return 0;
}
